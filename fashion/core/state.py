from decimal import Decimal
from typing import TypedDict

from fashion.models.base import ModelUsage
from fashion.core.schemas import Appeal, CartItem, CheckoutResult, CriticDecision, CuratorAction, ImageFeedback
from fashion.core.schemas import InspirationImage, Interaction, Message, Product, Proposal, ShoppingConstraints, StyleProfile, StyleReference


class FashionState(TypedDict, total=False):
    # Intake
    inspiration_images: list[str]
    inspiration_text: str | None
    categories: dict[str, int]
    budget: Decimal
    size: str
    confirmed_style: StyleProfile  # Optional entry point for controlled evaluation.

    # Conversation
    messages: list[Message]
    action: CuratorAction | None  # the Curator's latest choice
    curator_steps: int  # actions since the user last spoke
    shop_requested: bool  # the user pressed "Go shopping"; the next Curator step shops

    # Style Curator
    liked: list[StyleReference]
    disliked: list[StyleReference]
    taste_profile: str
    suggested_images: list[InspirationImage]
    reviewed_image_urls: set[str]
    pending_ratings: list[ImageFeedback]  # feedback not yet written into the profile
    pending_removed: list[CartItem]
    pending_note: str | None
    removed_item_ids: set[str]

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
    tokens_used: int
    usage: ModelUsage
    shopping_seconds: float

    # Purchase (Curator)
    checkout_session_id: str
    checkout_result: CheckoutResult | None  # cleared when the cart changes


def constraints_from(state: FashionState) -> ShoppingConstraints:
    return ShoppingConstraints(categories=state["categories"], budget=state["budget"], size=state["size"])


def style_from(state: FashionState) -> StyleProfile:
    return StyleProfile(
        taste_profile=state["taste_profile"],
        liked=state["liked"],
        disliked=state["disliked"],
    )


def record_proposal(product: Product) -> Interaction:
    return Interaction(sender="shopper", recipient="critic", event="proposal",
                       product_id=product.id, product=product)
