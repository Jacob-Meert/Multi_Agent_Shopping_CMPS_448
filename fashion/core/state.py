from decimal import Decimal
from typing import TypedDict

from fashion.core.config import LIKED_LIMIT
from fashion.core.rules import append_fifo
from fashion.models.base import ModelUsage
from fashion.core.schemas import Appeal, CartItem, CheckoutResult, CriticDecision, CuratorAction
from fashion.core.schemas import InspirationImage, Interaction, Message, Product, Proposal, RetailerCart, ShoppingConstraints, StyleProfile, StyleReference


class FashionState(TypedDict, total=False):
    # Intake
    inspiration_images: list[str]
    inspiration_text: str | None
    categories: dict[str, int]
    budget: Decimal | None
    size: str | None
    request: str
    confirmed_style: StyleProfile  # Optional entry point for controlled evaluation.

    # Conversation
    messages: list[Message]
    action: CuratorAction | None  # the Curator's latest choice
    curator_steps: int  # actions since the user last spoke

    # Style Curator
    liked: list[StyleReference]  # user uploads, or a preset style
    taste_profile: str
    style_confirmed: bool  # set only by the user's button; unlocks shopping
    board: list[InspirationImage]  # photos the Curator approved and the user kept
    board_changed: bool  # not yet written into the profile
    reviewed_image_urls: set[str]
    pending_note: str | None
    removed_item_ids: set[str]
    appearances: dict[str, str]  # product ID to the Shopper's description, so no photo is viewed twice

    # Shopping
    cart: list[CartItem]
    rejected_item_ids: set[str]
    unavailable_item_ids: set[str]
    appealed_item_ids: set[str]
    current_proposal: Proposal | None
    current_decision: CriticDecision | None
    current_appeal: Appeal | None
    last_rejection_reason: str | None
    stop_reason: str | None
    proposed_count: int
    interactions: list[Interaction]

    # Elapsed time and token usage
    window_started_at: float
    window_start_tokens: int
    tokens_used: int
    usage: ModelUsage
    shopping_seconds: float

    # Purchase (Curator)
    checkout_session_id: str
    retailer_carts: dict[str, RetailerCart]  # store carts, kept matching the cart
    unsynced_stores: list[str]
    checkout_result: CheckoutResult | None  # cleared when the cart changes


def constraints_from(state: FashionState) -> ShoppingConstraints:
    return ShoppingConstraints(categories=state["categories"], budget=state["budget"], size=state["size"],
                               request=state.get("request", ""))


def style_from(state: FashionState) -> StyleProfile:
    return StyleProfile(
        taste_profile=state["taste_profile"],
        liked=append_fifo(state["liked"], (StyleReference(image_url=image.image_url, description=image.description)
                                           for image in state.get("board", [])), LIKED_LIMIT),
    )


def record_proposal(product: Product) -> Interaction:
    return Interaction(sender="shopper", recipient="critic", event="proposal",
                       product_id=product.id, product=product)
