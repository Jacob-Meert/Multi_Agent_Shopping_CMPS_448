"""Main graph: the Curator chats with the user, runs tools, and hands off to the shopping subgraph."""

from collections import Counter
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from fashion.agents.base import Agents
from fashion.core.config import BOARD_SIZE, INSPIRATION_VIEW_LIMIT, LIKED_LIMIT, SEARCHES_PER_MESSAGE, Settings
from fashion.models.base import ModelSession, ModelUsage, MultimodalModel
from fashion.pipeline.carts import sync_carts
from fashion.pipeline.nodes import with_model
from fashion.core.schemas import Appeal, CartItem, CheckoutResult, CriticDecision, Finish, InspirationImage
from fashion.core.schemas import ItemRequest, Interaction, Message, Product, Proposal, Purchase, RemoveImages, RemoveItems, Reply
from fashion.core.schemas import RetailerCart, SearchInspiration, SetConstraints, Shop, StyleProfile, StyleReference, UpdateProfile, UserInput, UserMessage
from fashion.pipeline.shopping import build_shopping_graph
from fashion.core.state import FashionState, style_from
from fashion.providers.carts import RetailerCartTool, VerificationTool
from fashion.core.rules import append_fifo, cart_total, missing_categories
from fashion.providers.images import ImageSearchError, ImageSearchTool
from fashion.providers.products import ProductSearchTool
from fashion.pipeline.purchase import run_purchase
from fashion.models.vision import view_inspiration, view_uploads


ACTIONS = (Reply, SearchInspiration, RemoveImages, UpdateProfile, RemoveItems, SetConstraints, Shop, Purchase, Finish)


def session_config(settings: Settings, thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": settings.recursion_limit}


def initial_state(user: UserInput, style: StyleProfile | None = None) -> FashionState:
    """Session defaults. A confirmed style skips the first profile rewrite."""
    return {
        **user.model_dump(),
        "messages": [Message(role="user", text=user.inspiration_text)] if user.inspiration_text else [],
        "action": None, "curator_steps": 0,
        "liked": append_fifo([], style.liked if style else [], LIKED_LIMIT),
        "taste_profile": style.taste_profile if style else "", "style_confirmed": style is not None,
        "board": [], "board_changed": False, "reviewed_image_urls": set(user.inspiration_images),
        "pending_note": None,
        "removed_item_ids": set(), "appearances": {}, "cart": [], "rejected_item_ids": set(),
        "unavailable_item_ids": set(), "appealed_item_ids": set(),
        "current_proposal": None, "current_decision": None, "current_appeal": None,
        "last_rejection_reason": None, "stop_reason": None, "proposed_count": 0, "interactions": [],
        "window_started_at": 0.0, "tokens_used": 0, "usage": ModelUsage(),
        "shopping_seconds": 0.0, "checkout_session_id": uuid4().hex,
        "retailer_carts": {}, "unsynced_stores": [], "checkout_result": None,
    }


def _intake_from(state: FashionState) -> UserInput:
    return UserInput(inspiration_images=state.get("inspiration_images", []),
                     inspiration_text=state.get("inspiration_text"),
                     categories=state.get("categories", {}), budget=state.get("budget"),
                     size=state.get("size"), request=state.get("request", ""))


STOP_REASONS = {
    "categories_filled": "Everything you asked for is in your cart.",
    "attempts_used": "I tried {tries} items this trip, the limit for one trip.",
    "budget_full": "The remaining budget can't fit another item.",
    "no_match": "The Shopper couldn't find anything else that fits your style.",
    "catalog_exhausted": "There are no more matching products in your size.",
    "search_failed": "The product search failed.",
}


def shopping_summary(state: FashionState) -> str:
    """What the user reads when a trip ends and the Curator wrote nothing, so a finished trip is never silent."""
    reason = STOP_REASONS.get(state["stop_reason"] or "", "Shopping stopped.").format(tries=state["proposed_count"])
    names = ", ".join(f"{item.product.name} (${item.product.price})" for item in state["cart"])
    text = f"Shopping finished. {reason} " + (f"Your cart has {names}, totaling ${cart_total(state['cart'])}."
                                               if names else "Nothing has been added to your cart yet.")
    missing = missing_categories(state["categories"], state["cart"])
    if missing:
        text += (" Still looking for " + ", ".join(f"{count} {category}" for category, count in missing.items())
                 + '. Say "keep going" to search more, or tell me what to change.')
    return text


def _say(state: FashionState, role: str, text: str) -> list[Message]:
    return state["messages"] + ([Message(role=role, text=text)] if text.strip() else [])


def _cart_view(state: FashionState) -> dict:
    return {
        "total": str(cart_total(state["cart"])),
        "budget": state["budget"] and str(state["budget"]),
        "missing_categories": missing_categories(state["categories"], state["cart"]),
        "stop_reason": state["stop_reason"],
        "unsynced_stores": state["unsynced_stores"],
    }


def _chat_payload(state: FashionState) -> dict:
    result = state["checkout_result"]
    return {
        "kind": "chat",
        "messages": [message.model_dump() for message in state["messages"] if message.role != "tool"],
        "cart": [item.model_dump(mode="json") for item in state["cart"]],
        **_cart_view(state),
        "taste_profile": state["taste_profile"],
        "style_confirmed": state["style_confirmed"],
        "positive_images": [item.image_url for item in state["liked"]],
        "images": [image.model_dump(mode="json") for image in state["board"]],
        "checkout": result and result.model_dump(mode="json", exclude={"retailer_carts"}),
    }


def _removal_issue(state: FashionState, ids: list[str]) -> str | None:
    return None if set(ids) <= {item.product.id for item in state["cart"]} else "Select items from the current cart."


def _action_issue(state: FashionState, action) -> str | None:
    """Reject actions the state cannot support. The Curator sees the reason and can recover."""
    if isinstance(action, SearchInspiration) and len(state["board"]) >= BOARD_SIZE:
        return "The board is full. Remove a photo with its X to make room."
    if isinstance(action, SearchInspiration) and _searches_since_user(state) >= SEARCHES_PER_MESSAGE:
        return (f"You already searched {SEARCHES_PER_MESSAGE} times for this message. Reply with what is on the "
                "board; the user can ask for more.")
    if isinstance(action, RemoveImages) and max(action.numbers) > len(state["board"]):
        return "Use the numbers of the photos on the board."
    if isinstance(action, RemoveItems):
        return _removal_issue(state, action.product_ids)
    if isinstance(action, Purchase) and not state["cart"]:
        return "The cart is empty."
    if isinstance(action, Shop) and not state["style_confirmed"]:
        return "The user has not pressed Go shopping. Keep refining the style and ask them to press it."
    if isinstance(action, Shop) and not action.items and not missing_categories(state["categories"], state["cart"]):
        return "There is nothing left to find. Ask the user what to look for."
    return None


def _recent_rejections(state: FashionState, limit: int = 3) -> list[str]:
    """The last few distinct reasons the Critic gave, so the Curator can explain an empty trip and adjust."""
    reasons: list[str] = []
    for event in reversed(state["interactions"]):
        if event.event in ("rejected", "appeal_rejected") and event.detail and event.detail not in reasons:
            reasons.append(event.detail)
            if len(reasons) == limit:
                break
    return reasons


def _searches_since_user(state: FashionState) -> int:
    count = 0
    for message in reversed(state["messages"]):
        if message.role == "user":
            break
        count += message.role == "tool" and message.text.startswith("search_inspiration")
    return count


def _is_remaining_budget(state: FashionState, budget) -> bool:
    """The budget is the total for the whole cart. Live, "keep going" once passed what was left of it instead,
    which shrank the user's budget by the cart total. That value is ignored and the budget kept."""
    return bool(state["cart"]) and state["budget"] is not None and budget == state["budget"] - cart_total(state["cart"])


def _remove_from_board(state: FashionState, urls: set[str]) -> FashionState:
    """The photo and its description are simply gone. reviewed_image_urls keeps it from coming back."""
    board = [image for image in state["board"] if image.image_url not in urls]
    return {"board": board, "board_changed": state["board_changed"] or len(board) < len(state["board"])}


def _record_removals(state: FashionState, ids: list[str]) -> FashionState:
    return {
        "cart": [item for item in state["cart"] if item.product.id not in ids],
        "removed_item_ids": state["removed_item_ids"] | set(ids),
        "checkout_result": None,
        "interactions": state["interactions"] + [Interaction(
            sender="user", recipient="curator", event="cart_feedback", detail=f"{len(ids)} products removed")],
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
    inspect_product_images: bool = True,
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
        context = {
            "messages": [message.model_dump() for message in state["messages"][-40:]],
            "taste_profile": state["taste_profile"],
            "style_confirmed": state["style_confirmed"],
            "size": state["size"],
            "cart": [{**item.product.model_dump(mode="json", exclude={"image_urls"}),
                      "appearance": item.appearance} for item in state["cart"]],
            **_cart_view(state),
            "board": [{"number": number, "summary": image.summary} for number, image in enumerate(state["board"], 1)],
            "open_spots": BOARD_SIZE - len(state["board"]),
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
        message = turn.message
        last = state["messages"][-1] if state["messages"] else None
        if turn.action.type == "reply" and not message.strip() and last and last.text.startswith("shop:"):
            message = shopping_summary(state)
        return {"action": turn.action, "curator_steps": steps, "messages": _say(state, "curator", message)}

    def reply(state: FashionState) -> FashionState:
        payload = _chat_payload(state)
        while True:
            answer = interrupt(payload)
            try:
                user = UserMessage.model_validate(answer)
                issue = _removal_issue(state, user.removed_ids)
                if issue:
                    raise ValueError(issue)
                break
            except ValueError as exc:  # includes ValidationError
                payload = {**payload, "error": str(exc)}
        update: FashionState = {}
        notes = [user.text.strip()] if user.text.strip() else []
        removed = {image.image_url for image in state["board"]} & set(user.removed_images)
        if removed:
            update.update(_remove_from_board(state, removed))
            notes.append(f"[Removed {len(removed)} {'photo' if len(removed) == 1 else 'photos'} from the board]")
        if user.removed_ids:
            names = [item.product.name for item in state["cart"] if item.product.id in user.removed_ids]
            update.update(_record_removals({**state, **update}, user.removed_ids))
            notes.append(f"[Removed {', '.join(names)}]")
        if user.text.strip() and not state["style_confirmed"]:
            update["pending_note"] = user.text.strip()  # a short answer still shapes the style
        if user.style_confirmed:
            update["style_confirmed"] = True
            notes.append("[Pressed Go shopping. The style is confirmed.]")
        return {**update, "curator_steps": 0, "messages": _say(state, "user", " ".join(notes))}

    def search_inspiration(state: FashionState, session: ModelSession) -> FashionState:
        query = state["action"].query
        try:
            found = curator_agent.search_images(images, query, state["reviewed_image_urls"])
        except ImageSearchError as exc:
            return {"messages": _say(state, "tool", f"search_inspiration failed: {exc}")}
        show = get_stream_writer()
        board, tried = list(state["board"]), 0
        # Fill the open spots, making up for declined photos until the view limit. Unreadable photos are not views.
        while tried < len(found) and len(board) < BOARD_SIZE and session.usage.model_calls < INSPIRATION_VIEW_LIMIT:
            batch = found[tried:tried + min(BOARD_SIZE - len(board), INSPIRATION_VIEW_LIMIT - session.usage.model_calls)]
            tried += len(batch)
            for image in view_inspiration(session, batch, state["taste_profile"], query):
                board.append(image)
                show({"inspiration": image.model_dump(mode="json")})
        added = len(board) - len(state["board"])
        return {
            "board": board,
            "board_changed": state["board_changed"] or added > 0,
            "reviewed_image_urls": state["reviewed_image_urls"] | {image.image_url for image in found[:tried]},
            "messages": _say(state, "tool", f"search_inspiration: viewed {session.usage.model_calls} images; added {added} to the board."),
        }

    def remove_images(state: FashionState) -> FashionState:
        numbers = set(state["action"].numbers)
        urls = {image.image_url for number, image in enumerate(state["board"], 1) if number in numbers}
        return {**_remove_from_board(state, urls),
                "messages": _say(state, "tool", f"remove_images: removed {len(urls)} photos from the board.")}

    def remove_items(state: FashionState) -> FashionState:
        ids = state["action"].product_ids
        return {**_record_removals(state, ids),
                "messages": _say(state, "tool", f"remove_items: removed {', '.join(ids)}.")}

    def update_profile(state: FashionState) -> FashionState:
        return {"pending_note": state["action"].note,
                "messages": _say(state, "tool", "update_profile: the preference was recorded.")}

    def set_constraints(state: FashionState) -> FashionState:
        action = state["action"]
        update: FashionState = {"checkout_result": None}  # links prepared under the old budget are stale
        changes = []
        if action.budget is not None:
            update["budget"] = action.budget
            changes.append(f"budget ${action.budget} total")
        if action.size is not None:
            update["size"] = action.size
            changes.append(f"size {action.size}")
        return {**update, "messages": _say(state, "tool", f"set_constraints: recorded {' and '.join(changes)}.")}

    def rewrite_profile(state: FashionState, session: ModelSession) -> FashionState:
        if not state["taste_profile"]:
            profile = curator_agent.rewrite_profile(session, _intake_from(state), uploads=state["liked"])
        elif state["board_changed"] or state["pending_note"]:
            profile = curator_agent.rewrite_profile(
                session, _intake_from(state), style_from(state), state["pending_note"])
        else:
            return {}
        return {"taste_profile": profile, "board_changed": False, "pending_note": None}

    def shop(state: FashionState) -> FashionState:
        action = state["action"]
        update: FashionState = {}
        if action.items:
            # A trip adds to the cart; an earlier unfilled request is replaced.
            target = Counter(item.product.category for item in state["cart"])
            for item in action.items:
                target[item.category] += item.count
            update["categories"] = dict(target)
        if action.budget is not None and not _is_remaining_budget(state, action.budget):
            update["budget"] = action.budget
        if action.size is not None:
            update["size"] = action.size
        if action.items or action.request:
            update["request"] = action.request
        return update

    def shopping_report(state: FashionState) -> FashionState:
        text = f"shop: finished ({state['stop_reason']}). "
        if state["stop_reason"] == "attempts_used":
            text += (f"Tried {state['proposed_count']} items, the limit for one trip. "
                     f"Still missing: {missing_categories(state['categories'], state['cart'])}. ")
        text += f"The cart has {len(state['cart'])} items totaling ${cart_total(state['cart'])}."
        reasons = _recent_rejections(state)
        if reasons:
            text += " Recent Critic rejection reasons: " + " | ".join(reasons)
        return {"messages": _say(state, "tool", text)}

    def purchase(state: FashionState, session: ModelSession) -> FashionState:
        update = run_purchase(state, session, critic=agents.critic, verification=verification,
                              retailer_carts=retailer_carts)
        result = update["checkout_result"]
        text = f"purchase: checkout links ready for {', '.join(result.checkout_links) or 'no retailers'}."
        if result.unavailable_retailers:
            text += f" Failed for {', '.join(result.unavailable_retailers)}; the user can retry."
        return {**update, "messages": _say(state, "tool", text)}

    def sync_store_carts(state: FashionState) -> FashionState:
        return sync_carts(retailer_carts, state)

    def after_curator(state: FashionState) -> str:
        action = state["action"]
        if action is None:
            return "curator"
        return END if isinstance(action, Finish) else action.type

    graph = StateGraph(FashionState)
    for node in (intake, reply, remove_images, remove_items, update_profile, set_constraints, shop,
                 shopping_report, sync_store_carts):
        graph.add_node(node.__name__, node)
    graph.add_node("view_photos", with_model(model, settings, view_photos))
    graph.add_node("search_inspiration", with_model(model, settings, search_inspiration))
    graph.add_node("curator", with_model(model, settings, curator))
    graph.add_node("rewrite_profile", with_model(model, settings, rewrite_profile))
    graph.add_node("shopping", build_shopping_graph(
        model=model, shopper=agents.shopper, critic=agents.critic, products=products,
        retailer_carts=retailer_carts, settings=settings, inspect_product_images=inspect_product_images))
    graph.add_node("purchase", with_model(model, settings, purchase))

    graph.add_conditional_edges("curator", after_curator, [
        "curator", "reply", "search_inspiration", "remove_images", "update_profile", "remove_items",
        "set_constraints", "shop",
        "purchase", END,
    ])
    for source, destination in (
        (START, "intake"), ("intake", "view_photos"), ("view_photos", "rewrite_profile"), ("rewrite_profile", "curator"),
        ("reply", "sync_store_carts"), ("sync_store_carts", "rewrite_profile"), ("remove_images", "rewrite_profile"),
        ("remove_items", "sync_store_carts"), ("update_profile", "rewrite_profile"),
        ("search_inspiration", "curator"),
        ("shop", "shopping"), ("shopping", "shopping_report"), ("shopping_report", "curator"),
        ("purchase", "curator"), ("set_constraints", "curator"),
    ):
        graph.add_edge(source, destination)

    checkpoint_types = (
        ModelUsage, StyleProfile, StyleReference, InspirationImage, Product, Proposal, CriticDecision,
        Appeal, CartItem, Interaction, RetailerCart, CheckoutResult, Message, ItemRequest, *ACTIONS,
    )
    serializer = JsonPlusSerializer(allowed_msgpack_modules=[
        (record.__module__, record.__name__) for record in checkpoint_types
    ])
    return graph.compile(checkpointer=InMemorySaver(serde=serializer))
