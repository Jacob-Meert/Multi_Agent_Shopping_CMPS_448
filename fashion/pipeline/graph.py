"""Main graph: the Curator chats with the user, runs tools, and hands off to the shopping subgraph."""

from collections import Counter
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from fashion.agents.base import Agents
from fashion.core.config import DISLIKED_LIMIT, INSPIRATION_VIEW_LIMIT, LIKED_LIMIT, Settings
from fashion.models.base import ModelSession, ModelUsage, MultimodalModel
from fashion.pipeline.nodes import with_model
from fashion.core.schemas import Appeal, CartItem, CheckoutResult, CriticDecision, Finish, ImageFeedback, InspirationImage
from fashion.core.schemas import ItemRequest, Interaction, Message, NumberedRating, Product, Proposal, Purchase, RateImages, RemoveItems, Reply
from fashion.core.schemas import RetailerCart, SearchInspiration, Shop, StyleProfile, StyleReference, UpdateProfile, UserInput, UserMessage
from fashion.pipeline.shopping import build_shopping_graph
from fashion.core.state import FashionState, style_from
from fashion.providers.carts import RetailerCartTool, VerificationTool
from fashion.core.rules import append_fifo, cart_total, missing_categories
from fashion.providers.images import ImageSearchTool
from fashion.providers.products import ProductSearchTool
from fashion.pipeline.purchase import run_purchase
from fashion.models.vision import view_inspiration, view_uploads


ACTIONS = (Reply, SearchInspiration, RateImages, UpdateProfile, RemoveItems, Shop, Purchase, Finish)


def session_config(settings: Settings, thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": settings.recursion_limit}


def initial_state(user: UserInput, style: StyleProfile | None = None) -> FashionState:
    """Session defaults. A confirmed style skips the first profile rewrite."""
    return {
        **user.model_dump(),
        "messages": [], "action": None, "curator_steps": 0, "shop_requested": False,
        "liked": append_fifo([], style.liked if style else [], LIKED_LIMIT),
        "disliked": append_fifo([], style.disliked if style else [], DISLIKED_LIMIT),
        "taste_profile": style.taste_profile if style else "",
        "suggested_images": [], "reviewed_image_urls": set(user.inspiration_images),
        "pending_ratings": [], "pending_removed": [], "pending_note": None,
        "removed_item_ids": set(), "cart": [], "rejected_item_ids": set(),
        "unavailable_item_ids": set(), "appealed_item_ids": set(),
        "current_proposal": None, "current_decision": None, "current_appeal": None,
        "last_rejection_reason": None, "stop_reason": None, "proposed_count": 0, "interactions": [],
        "window_started_at": 0.0, "tokens_used": 0, "usage": ModelUsage(),
        "shopping_seconds": 0.0, "checkout_session_id": uuid4().hex, "checkout_result": None,
    }


def _intake_from(state: FashionState) -> UserInput:
    return UserInput(inspiration_images=state.get("inspiration_images", []),
                     inspiration_text=state.get("inspiration_text"),
                     categories=state["categories"], budget=state["budget"], size=state["size"])


def _say(state: FashionState, role: str, text: str) -> list[Message]:
    return state["messages"] + ([Message(role=role, text=text)] if text.strip() else [])


def _cart_view(state: FashionState) -> dict:
    return {
        "total": str(cart_total(state["cart"])),
        "budget": str(state["budget"]),
        "missing_categories": missing_categories(state["categories"], state["cart"]),
        "stop_reason": state["stop_reason"],
    }


def _chat_payload(state: FashionState) -> dict:
    result = state["checkout_result"]
    return {
        "kind": "chat",
        "messages": [message.model_dump() for message in state["messages"] if message.role != "tool"],
        "cart": [item.model_dump(mode="json") for item in state["cart"]],
        **_cart_view(state),
        "taste_profile": state["taste_profile"],
        "positive_images": [item.image_url for item in state["liked"]],
        "images": [image.model_dump(mode="json") for image in state["suggested_images"]],
        "checkout": result and result.model_dump(mode="json", exclude={"retailer_carts"}),
    }


def _rating_issue(state: FashionState, ratings: list[ImageFeedback]) -> str | None:
    rated = [rating.image_url for rating in ratings]
    if len(set(rated)) != len(rated) or not set(rated) <= {image.image_url for image in state["suggested_images"]}:
        return "Rate each currently suggested image at most once."
    return None


def _removal_issue(state: FashionState, ids: list[str]) -> str | None:
    return None if set(ids) <= {item.product.id for item in state["cart"]} else "Select items from the current cart."


def _numbered_ratings(state: FashionState, action: RateImages) -> list[ImageFeedback]:
    return [ImageFeedback(image_url=state["suggested_images"][rating.number - 1].image_url,
                          approved=rating.approved, reason=rating.reason) for rating in action.ratings]


def _action_issue(state: FashionState, action) -> str | None:
    """Reject actions the state cannot support. The Curator sees the reason and can recover."""
    if isinstance(action, RateImages):
        if any(rating.number > len(state["suggested_images"]) for rating in action.ratings):
            return "Use the numbers of the currently suggested images."
        return _rating_issue(state, _numbered_ratings(state, action))
    if isinstance(action, RemoveItems):
        return _removal_issue(state, action.product_ids)
    if isinstance(action, Purchase) and not state["cart"]:
        return "The cart is empty."
    if isinstance(action, Shop) and not action.items and not missing_categories(state["categories"], state["cart"]):
        return "Every requested item is in the cart. Ask the user what else to look for."
    return None


def _record_ratings(state: FashionState, ratings: list[ImageFeedback]) -> FashionState:
    rated = {rating.image_url for rating in ratings}
    shown = {image.image_url: image.description for image in state["suggested_images"]}
    liked, disliked = ([StyleReference(image_url=rating.image_url, description=shown[rating.image_url],
                                       reason=rating.reason) for rating in ratings if rating.approved is approved]
                       for approved in (True, False))
    return {
        "pending_ratings": state["pending_ratings"] + ratings,
        "liked": append_fifo(state["liked"], liked, LIKED_LIMIT),
        "disliked": append_fifo(state["disliked"], disliked, DISLIKED_LIMIT),
        "suggested_images": [image for image in state["suggested_images"] if image.image_url not in rated],
        "interactions": state["interactions"] + [Interaction(
            sender="user", recipient="curator", event="style_feedback", detail=f"{len(ratings)} images rated")],
    }


def _record_removals(state: FashionState, ids: list[str]) -> FashionState:
    removed = [item for item in state["cart"] if item.product.id in ids]
    return {
        "cart": [item for item in state["cart"] if item.product.id not in ids],
        "pending_removed": state["pending_removed"] + removed,
        "removed_item_ids": state["removed_item_ids"] | set(ids),
        "disliked": append_fifo(state["disliked"], (StyleReference(
            image_url=next(iter(item.product.image_urls), ""), reason="Removed from the cart.",
            description=f"{item.product.name}. {item.product.description}\n{item.appearance}") for item in removed),
            DISLIKED_LIMIT),
        "checkout_result": None,
        "interactions": state["interactions"] + [Interaction(
            sender="user", recipient="curator", event="cart_feedback", detail=f"{len(removed)} products removed")],
    }


def build_graph(
    *,
    model: MultimodalModel,
    products: ProductSearchTool,
    images: ImageSearchTool,
    verification: VerificationTool,
    retailer_carts: RetailerCartTool,
    agents: Agents = Agents(),
    settings: Settings | None = None,
):
    settings = settings or Settings()
    curator_agent = agents.curator

    def intake(state: FashionState) -> FashionState:
        return initial_state(_intake_from(state), state.get("confirmed_style"))

    def view_photos(state: FashionState, session: ModelSession) -> FashionState:
        if state["taste_profile"]:
            return {}
        return {"liked": view_uploads(session, state["inspiration_images"][-LIKED_LIMIT:])}

    def curator(state: FashionState, session: ModelSession) -> FashionState:
        steps = state["curator_steps"] + 1
        if steps > settings.max_curator_steps:
            return {"action": Reply(type="reply"),
                    "messages": _say(state, "curator", "I got stuck on that. How would you like to continue?")}
        if state["shop_requested"]:
            # The "Go shopping" button is a direct command, so the model is not asked to interpret it.
            action = Shop(type="shop")
            issue = _action_issue(state, action)
            if issue:
                return {"shop_requested": False, "action": None, "curator_steps": steps,
                        "messages": _say(state, "tool", f"shop failed: {issue}")}
            return {"shop_requested": False, "action": action, "curator_steps": steps}
        context = {
            "messages": [message.model_dump() for message in state["messages"][-40:]],
            "taste_profile": state["taste_profile"],
            "size": state["size"],
            "cart": [{**item.product.model_dump(mode="json", exclude={"image_urls"}),
                      "appearance": item.appearance} for item in state["cart"]],
            **_cart_view(state),
            "suggested_images": [{"number": number, "summary": image.summary, "source_url": image.source_url}
                                 for number, image in enumerate(state["suggested_images"], 1)],
            "checkout": _chat_payload(state)["checkout"],
        }
        try:
            turn = curator_agent.take_turn(session, style_from(state), context)
        except ValidationError as exc:
            return {"action": None, "curator_steps": steps, "messages": _say(state, "tool", f"Invalid action: {exc}")}
        issue = _action_issue(state, turn.action)
        if issue:
            return {"action": None, "curator_steps": steps,
                    "messages": _say(state, "tool", f"{turn.action.type} failed: {issue}")}
        return {"action": turn.action, "curator_steps": steps, "messages": _say(state, "curator", turn.message)}

    def reply(state: FashionState) -> FashionState:
        payload = _chat_payload(state)
        while True:
            answer = interrupt(payload)
            try:
                user = UserMessage.model_validate(answer)
                issue = _rating_issue(state, user.ratings) or _removal_issue(state, user.removed_ids)
                if issue:
                    raise ValueError(issue)
                break
            except ValueError as exc:  # includes ValidationError
                payload = {**payload, "error": str(exc)}
        update: FashionState = {}
        notes = [user.text.strip()] if user.text.strip() else []
        if user.ratings:
            update.update(_record_ratings(state, user.ratings))
            notes.append(f"[Rated {len(user.ratings)} images]")
        if user.removed_ids:
            names = [item.product.name for item in state["cart"] if item.product.id in user.removed_ids]
            update.update(_record_removals({**state, **update}, user.removed_ids))
            notes.append(f"[Removed {', '.join(names)}]")
        if user.shop:
            update["shop_requested"] = True
            notes.append("[Pressed Go shopping]")
        return {**update, "curator_steps": 0, "messages": _say(state, "user", " ".join(notes))}

    def search_inspiration(state: FashionState, session: ModelSession) -> FashionState:
        found = curator_agent.search_images(images, state["action"].query, style_from(state),
                                            state["reviewed_image_urls"])[:INSPIRATION_VIEW_LIMIT]
        matches = view_inspiration(session, found, state["taste_profile"], state["action"].query)
        return {
            "suggested_images": matches,
            "reviewed_image_urls": state["reviewed_image_urls"] | {image.image_url for image in found},
            "messages": _say(state, "tool", f"search_inspiration: viewed {len(found)} images; {len(matches)} matches are shown to the user."),
        }

    def rate_images(state: FashionState) -> FashionState:
        ratings = _numbered_ratings(state, state["action"])
        return {**_record_ratings(state, ratings),
                "messages": _say(state, "tool", f"rate_images: recorded {len(ratings)} ratings.")}

    def remove_items(state: FashionState) -> FashionState:
        ids = state["action"].product_ids
        return {**_record_removals(state, ids),
                "messages": _say(state, "tool", f"remove_items: removed {', '.join(ids)}.")}

    def update_profile(state: FashionState) -> FashionState:
        return {"pending_note": state["action"].note,
                "messages": _say(state, "tool", "update_profile: the preference was recorded.")}

    def rewrite_profile(state: FashionState, session: ModelSession) -> FashionState:
        if not state["taste_profile"]:
            profile = curator_agent.rewrite_profile(session, _intake_from(state), uploads=state["liked"])
        elif state["pending_ratings"] or state["pending_removed"] or state["pending_note"]:
            profile = curator_agent.rewrite_profile(
                session, _intake_from(state), style_from(state), state["pending_ratings"],
                state["pending_removed"], state["pending_note"])
        else:
            return {}
        return {"taste_profile": profile, "pending_ratings": [], "pending_removed": [], "pending_note": None}

    def shop(state: FashionState) -> FashionState:
        action = state["action"]
        update: FashionState = {"suggested_images": []}
        if action.items:
            # A trip adds to the cart; an earlier unfilled request is replaced.
            target = Counter(item.product.category for item in state["cart"])
            for item in action.items:
                target[item.category] += item.count
            update["categories"] = dict(target)
        if action.budget is not None:
            update["budget"] = action.budget
        return update

    def shopping_report(state: FashionState) -> FashionState:
        return {"messages": _say(state, "tool", f"shop: finished ({state['stop_reason']}). "
                                 f"The cart has {len(state['cart'])} items totaling ${cart_total(state['cart'])}.")}

    def purchase(state: FashionState, session: ModelSession) -> FashionState:
        update = run_purchase(state, session, critic=agents.critic, verification=verification,
                              retailer_carts=retailer_carts)
        result = update["checkout_result"]
        text = f"purchase: checkout links ready for {', '.join(result.checkout_links) or 'no retailers'}."
        if result.unavailable_retailers:
            text += f" Failed for {', '.join(result.unavailable_retailers)}; the user can retry."
        return {**update, "messages": _say(state, "tool", text)}

    def after_curator(state: FashionState) -> str:
        action = state["action"]
        if action is None:
            return "curator"
        return END if isinstance(action, Finish) else action.type

    graph = StateGraph(FashionState)
    for node in (intake, reply, rate_images, remove_items, update_profile, shop,
                 shopping_report):
        graph.add_node(node.__name__, node)
    graph.add_node("view_photos", with_model(model, settings, view_photos))
    graph.add_node("search_inspiration", with_model(model, settings, search_inspiration))
    graph.add_node("curator", with_model(model, settings, curator))
    graph.add_node("rewrite_profile", with_model(model, settings, rewrite_profile))
    graph.add_node("shopping", build_shopping_graph(
        model=model, shopper=agents.shopper, critic=agents.critic, products=products, settings=settings))
    graph.add_node("purchase", with_model(model, settings, purchase))

    graph.add_conditional_edges("curator", after_curator, [
        "curator", "reply", "search_inspiration", "rate_images", "update_profile", "remove_items", "shop",
        "purchase", END,
    ])
    for source, destination in (
        (START, "intake"), ("intake", "view_photos"), ("view_photos", "rewrite_profile"), ("rewrite_profile", "curator"),
        ("reply", "rewrite_profile"), ("rate_images", "rewrite_profile"),
        ("remove_items", "rewrite_profile"), ("update_profile", "rewrite_profile"),
        ("search_inspiration", "curator"),
        ("shop", "shopping"), ("shopping", "shopping_report"), ("shopping_report", "curator"),
        ("purchase", "curator"),
    ):
        graph.add_edge(source, destination)

    checkpoint_types = (
        ModelUsage, StyleProfile, StyleReference, InspirationImage, ImageFeedback, Product, Proposal, CriticDecision,
        Appeal, CartItem, Interaction, RetailerCart, CheckoutResult, Message, NumberedRating, ItemRequest, *ACTIONS,
    )
    serializer = JsonPlusSerializer(allowed_msgpack_modules=[
        (record.__module__, record.__name__) for record in checkpoint_types
    ])
    return graph.compile(checkpointer=InMemorySaver(serde=serializer))
