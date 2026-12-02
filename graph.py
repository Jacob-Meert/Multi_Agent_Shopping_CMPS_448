from collections.abc import Callable
from time import monotonic
from typing import TypeVar
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from agents import critic, curator, purchaser, shopper
from config import NEGATIVE_IMAGE_LIMIT, POSITIVE_IMAGE_LIMIT, Settings
from llm import ModelSession, ModelUsage, MultimodalModel
from schemas import Appeal, CartItem, CartReview, CheckoutResult, CriticDecision, ExtendShopping
from schemas import InspirationImage, Interaction, Product, Proposal, Record, RetailerCart
from schemas import StyleFeedback, StyleProfile, UserDecision, UserInput
from state import FashionState, constraints_from, record_proposal, style_from
from tools.cart import RetailerCartTool, VerificationTool
from tools.constraints import append_fifo, can_appeal, cart_total, cutoff_reason, missing_categories
from tools.constraints import proposal_allowed, remaining_budget
from tools.image_search import ImageSearchTool
from tools.product_search import ProductSearchTool


Response = TypeVar("Response", bound=Record)
CUTOFFS = {"time_cutoff", "token_cutoff", "proposal_limit"}


def session_config(settings: Settings, thread_id: str, cart_size: int = 0) -> RunnableConfig:
    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": settings.recursion_limit + 2 * cart_size,
    }


def _intake_from(state: FashionState) -> UserInput:
    return UserInput(
        inspiration_images=state.get("inspiration_images", []),
        inspiration_text=state.get("inspiration_text"),
        categories=state["categories"], budget=state["budget"], size=state["size"],
    )


def _prompt(
    payload: dict,
    schema: type[Response],
    validate: Callable[[Response], None] | None = None,
) -> Response:
    while True:
        answer = interrupt(payload)
        try:
            response = schema.model_validate(answer)
            if validate:
                validate(response)
        except (ValidationError, ValueError) as exc:
            payload = {**payload, "error": str(exc)}
        else:
            return response


def _cart_payload(state: FashionState) -> dict:
    return {
        "cart": [item.model_dump(mode="json") for item in state["cart"]],
        "total": str(cart_total(state["cart"])),
        "budget": str(state["budget"]),
        "missing_categories": missing_categories(state["categories"], state["cart"]),
    }


def build_graph(
    *,
    model: MultimodalModel,
    products: ProductSearchTool,
    images: ImageSearchTool,
    verification: VerificationTool,
    retailer_carts: RetailerCartTool,
    settings: Settings | None = None,
):
    settings = settings or Settings()

    def with_model(node: Callable[[FashionState, ModelSession], FashionState]):
        def run(state: FashionState) -> FashionState:
            session = ModelSession(model, settings)
            update = node(state, session)
            usage = state["usage"].add(session.usage)
            return {**update, "usage": usage, "tokens_used": usage.total_tokens}
        return run

    def intake(state: FashionState) -> FashionState:
        user = _intake_from(state)
        confirmed = state.get("confirmed_style")
        return {
            **user.model_dump(),
            "positive_images": append_fifo([], confirmed.positive_images if confirmed else user.inspiration_images,
                                           POSITIVE_IMAGE_LIMIT),
            "negative_images": append_fifo([], confirmed.negative_images if confirmed else [], NEGATIVE_IMAGE_LIMIT),
            "taste_profile": confirmed.taste_profile if confirmed else "",
            "style_confirmed": confirmed is not None,
            "suggested_images": [],
            "reviewed_image_urls": set(user.inspiration_images),
            "removed_items": [],
            "removed_item_ids": set(),
            "cart": [],
            "rejected_item_ids": set(),
            "unavailable_item_ids": set(),
            "appealed_item_ids": set(),
            "current_proposal": None,
            "current_decision": None,
            "current_appeal": None,
            "appeal_used": False,
            "last_rejection_reason": None,
            "stop_reason": None,
            "interactions": [],
            "loop_started_at": 0.0,
            "window_started_at": 0.0,
            "window_start_tokens": 0,
            "tokens_used": 0,
            "usage": ModelUsage(),
            "shopping_seconds": 0.0,
            "proposed_count": 0,
            "checkout_session_id": uuid4().hex,
            "retailer_carts": {},
            "checkout_links": [],
        }

    def curator_search(state: FashionState, session: ModelSession) -> FashionState:
        profile = state["taste_profile"] or curator.rewrite_profile(session, _intake_from(state))
        style = style_from({**state, "taste_profile": profile})
        return {
            "taste_profile": profile,
            "suggested_images": curator.search_images(images, style, state["reviewed_image_urls"]),
        }

    def user_style_feedback(state: FashionState, session: ModelSession) -> FashionState:
        suggested = state["suggested_images"]

        def validate(response: StyleFeedback) -> None:
            rated = [item.image_url for item in response.ratings]
            if len(rated) != len(suggested) or set(rated) != {image.image_url for image in suggested}:
                raise ValueError("Approve or deny each suggested image exactly once.")

        feedback = _prompt({
            "kind": "style_feedback",
            "images": [image.model_dump(mode="json") for image in suggested],
            "taste_profile": state["taste_profile"],
            "positive_images": state["positive_images"],
        }, StyleFeedback, validate)
        ratings = {rating.image_url: rating for rating in feedback.ratings}
        ordered = [ratings[image.image_url] for image in suggested]
        positives = append_fifo(state["positive_images"],
                                (rating.image_url for rating in ordered if rating.approved), POSITIVE_IMAGE_LIMIT)
        profile = state["taste_profile"]
        if ordered:
            profile = curator.rewrite_profile(session, _intake_from(state), style_from(state), ordered)
        return {
            "positive_images": positives,
            "taste_profile": profile,
            "style_confirmed": feedback.confirmed,
            "reviewed_image_urls": state["reviewed_image_urls"] | set(ratings),
            "interactions": state["interactions"] + [
                Interaction(sender="user", recipient="curator", event="style_feedback",
                            detail=f"{len(ordered)} images rated; confirmed={feedback.confirmed}")
            ],
        }

    def start_window(state: FashionState) -> FashionState:
        return {"window_started_at": monotonic(), "window_start_tokens": state["tokens_used"],
                "proposed_count": 0, "stop_reason": None}

    def start_shopping(state: FashionState) -> FashionState:
        window = start_window(state)
        return {**window, "loop_started_at": window["window_started_at"], "unavailable_item_ids": set(),
                "current_proposal": None, "current_decision": None, "current_appeal": None,
                "appeal_used": False}

    def shopper_propose(state: FashionState, session: ModelSession) -> FashionState:
        excluded = state["rejected_item_ids"] | state["unavailable_item_ids"] | state["removed_item_ids"]
        turn = shopper.propose(session, products, style_from(state), constraints_from(state),
                               state["cart"], excluded, state["last_rejection_reason"])
        update: FashionState = {
            "current_proposal": None, "current_decision": None, "current_appeal": None, "appeal_used": False,
            "proposed_count": state["proposed_count"] + 1, "stop_reason": turn.stop_reason,
        }
        if turn.unavailable_id:
            update["unavailable_item_ids"] = state["unavailable_item_ids"] | {turn.unavailable_id}
        if turn.proposal:
            product = turn.proposal.product
            if not proposal_allowed(product.id, state["cart"], excluded):
                raise ValueError("The Shopper returned a duplicate or excluded product.")
            update["current_proposal"] = turn.proposal
            update["interactions"] = state["interactions"] + [record_proposal(product)]
        return update

    def judge(state: FashionState, session: ModelSession, *, final: bool = False) -> FashionState:
        proposal = state["current_proposal"]
        assert proposal is not None
        appeal = state["current_appeal"] if final else None
        initial_decision = state["current_decision"] if final else None
        decision = critic.judge(
            session, style_from(state), constraints_from(state), state["cart"], proposal,
            appeal, initial_decision.reason if initial_decision else None,
        )
        product = proposal.product
        event = "appeal_approved" if decision.approved else "appeal_rejected"
        if not final:
            event = "approved" if decision.approved else "rejected"
        update: FashionState = {
            "current_decision": decision,
            "interactions": state["interactions"] + [
                Interaction(sender="critic", recipient="shopper", event=event,
                            product_id=product.id, detail=None if decision.approved else decision.reason)
            ],
        }
        if decision.approved:
            update["cart"] = state["cart"] + [CartItem(product=product, size=state["size"])]
            if final:
                update["last_rejection_reason"] = None
        else:
            update["last_rejection_reason"] = decision.reason
            if final:
                update["rejected_item_ids"] = state["rejected_item_ids"] | {product.id}
        return update

    def shopper_appeal(state: FashionState, session: ModelSession) -> FashionState:
        proposal = state["current_proposal"]
        decision = state["current_decision"]
        assert proposal is not None and isinstance(decision, CriticDecision)
        product_id = proposal.product.id
        appeal = None
        if can_appeal(product_id, state["appealed_item_ids"]):
            appeal = shopper.consider_appeal(session, style_from(state), constraints_from(state),
                                             state["cart"], proposal, decision.reason)
        if appeal:
            if appeal.product_id != product_id:
                raise ValueError("An appeal must refer to the current proposal.")
            return {
                "current_appeal": appeal, "appeal_used": True,
                "appealed_item_ids": state["appealed_item_ids"] | {product_id},
                "interactions": state["interactions"] + [
                    Interaction(sender="shopper", recipient="critic", event="appeal",
                                product_id=product_id, detail=appeal.argument)
                ],
            }
        return {"rejected_item_ids": state["rejected_item_ids"] | {product_id}}

    def stop_check(state: FashionState) -> FashionState:
        elapsed = monotonic() - state["window_started_at"]
        reason = state["stop_reason"]
        if not missing_categories(state["categories"], state["cart"]):
            reason = "categories_filled"
        if reason is None:
            reason = cutoff_reason(settings, elapsed, state["tokens_used"] - state["window_start_tokens"],
                                   state["proposed_count"])
        if reason is None:
            return {}
        return {"stop_reason": reason, "shopping_seconds": state["shopping_seconds"] + elapsed}

    def user_extend_prompt(state: FashionState) -> FashionState:
        response = _prompt({
            "kind": "extend", "reason": state["stop_reason"], **_cart_payload(state),
            "tokens_used": state["tokens_used"] - state["window_start_tokens"],
            "shopping_seconds": state["shopping_seconds"],
        }, ExtendShopping)
        return {"user_action": "extend" if response.extend else "review"}

    def user_cart_review(state: FashionState) -> FashionState:
        def validate(response: CartReview) -> None:
            if not response.removed_ids <= {item.product.id for item in state["cart"]}:
                raise ValueError("Select items from the current cart.")

        response = _prompt({
            "kind": "cart_review", "reason": state["stop_reason"], **_cart_payload(state),
        }, CartReview, validate)
        return {
            "removed_items": [item for item in state["cart"] if item.product.id in response.removed_ids],
            "cart": [item for item in state["cart"] if item.product.id not in response.removed_ids],
            "removed_item_ids": state["removed_item_ids"] | response.removed_ids,
        }

    def curator_update_profile(state: FashionState, session: ModelSession) -> FashionState:
        removed = state["removed_items"]
        if not removed:
            return {}
        negatives = append_fifo(state["negative_images"],
                                (url for item in removed for url in item.product.image_urls), NEGATIVE_IMAGE_LIMIT)
        style = style_from({**state, "negative_images": negatives})
        return {
            "negative_images": negatives,
            "taste_profile": curator.rewrite_profile(session, _intake_from(state), style, removed=removed),
            "interactions": state["interactions"] + [
                Interaction(sender="user", recipient="curator", event="cart_feedback",
                            detail=f"{len(removed)} products removed")
            ],
        }

    def user_decision(state: FashionState) -> FashionState:
        result = _prompt({"kind": "decision", **_cart_payload(state)}, UserDecision)
        return {"user_action": result.action, "style_confirmed": result.action != "redo_style"}

    def purchaser_verify(state: FashionState) -> FashionState:
        cart = purchaser.verify(verification, constraints_from(state), state["cart"])
        return {"cart": cart}

    def critic_trim(state: FashionState, session: ModelSession) -> FashionState:
        cart = critic.trim(session, style_from(state), constraints_from(state), state["cart"])
        removed = len(state["cart"]) - len(cart)
        return {
            "cart": cart,
            "interactions": state["interactions"] + [
                Interaction(sender="purchaser", recipient="critic", event="budget_overflow"),
                Interaction(sender="critic", recipient="purchaser", event="budget_trim", detail=str(removed)),
            ],
        }

    def purchaser_checkout(state: FashionState, session: ModelSession) -> FashionState:
        result = purchaser.checkout(session, retailer_carts, constraints_from(state), state["cart"],
                                    state["checkout_session_id"])
        return {
            "checkout_result": result,
            "retailer_carts": result.retailer_carts,
            "checkout_links": list(result.checkout_links.values()),
            "interactions": state["interactions"] + [
                Interaction(sender="purchaser", recipient="user", event="checkout_prepared")
            ],
        }

    graph = StateGraph(FashionState)
    for node in (
        intake, start_shopping, start_window, stop_check, user_extend_prompt,
        user_cart_review, user_decision, purchaser_verify,
    ):
        graph.add_node(node.__name__, node)
    for node in (
        curator_search, user_style_feedback, shopper_propose, shopper_appeal,
        curator_update_profile, critic_trim, purchaser_checkout,
    ):
        graph.add_node(node.__name__, with_model(node))
    graph.add_node("critic_judge", with_model(judge))
    graph.add_node("critic_appeal", with_model(lambda state, session: judge(state, session, final=True)))

    def after_style(state: FashionState) -> str:
        return "start_shopping" if state["style_confirmed"] else "curator_search"

    def after_stop_check(state: FashionState) -> str:
        if state["stop_reason"] in CUTOFFS:
            return "user_extend_prompt"
        return "user_cart_review" if state["stop_reason"] else "shopper_propose"

    def after_initial_judgment(state: FashionState) -> str:
        decision = state["current_decision"]
        return "stop_check" if decision and decision.approved else "shopper_appeal"

    def after_verification(state: FashionState) -> str:
        return "critic_trim" if remaining_budget(state["budget"], state["cart"]) < 0 else "purchaser_checkout"

    def after_user_decision(state: FashionState) -> str:
        return {"purchase": "purchaser_verify", "redo_style": "curator_search",
                "shop_again": "start_shopping"}[state["user_action"]]

    for source, destination in (
        (START, "intake"), ("curator_search", "user_style_feedback"), ("start_shopping", "stop_check"),
        ("critic_appeal", "stop_check"), ("start_window", "stop_check"),
        ("user_cart_review", "curator_update_profile"), ("curator_update_profile", "user_decision"),
        ("purchaser_checkout", END),
    ):
        graph.add_edge(source, destination)
    for source, route, destinations in (
        ("intake", after_style, ["start_shopping", "curator_search"]),
        ("user_style_feedback", after_style, ["start_shopping", "curator_search"]),
        ("shopper_propose", lambda state: "critic_judge" if state["current_proposal"] else "stop_check",
         ["critic_judge", "stop_check"]),
        ("critic_judge", after_initial_judgment, ["stop_check", "shopper_appeal"]),
        ("shopper_appeal", lambda state: "critic_appeal" if state["current_appeal"] else "stop_check",
         ["critic_appeal", "stop_check"]),
        ("stop_check", after_stop_check, ["shopper_propose", "user_cart_review", "user_extend_prompt"]),
        ("user_extend_prompt", lambda state: "start_window" if state["user_action"] == "extend" else "user_cart_review",
         ["start_window", "user_cart_review"]),
        ("user_decision", after_user_decision, ["purchaser_verify", "curator_search", "start_shopping"]),
        ("purchaser_verify", after_verification, ["critic_trim", "purchaser_checkout"]),
        ("critic_trim", after_verification, ["critic_trim", "purchaser_checkout"]),
    ):
        graph.add_conditional_edges(source, route, destinations)
    checkpoint_types = (
        ModelUsage, StyleProfile, InspirationImage, Product, Proposal, CriticDecision,
        Appeal, CartItem, Interaction, RetailerCart, CheckoutResult,
    )
    serializer = JsonPlusSerializer(allowed_msgpack_modules=[
        (record.__module__, record.__name__) for record in checkpoint_types
    ])
    return graph.compile(checkpointer=InMemorySaver(serde=serializer))
