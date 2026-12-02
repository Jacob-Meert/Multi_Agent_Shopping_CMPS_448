from decimal import Decimal
from typing import TypedDict

from llm import ModelUsage
from schemas import Appeal, CartItem, CheckoutResult, CriticDecision, InspirationImage
from schemas import Interaction, Product, Proposal, RetailerCart, ShoppingConstraints, StyleProfile


class FashionState(TypedDict, total=False):
    # Intake
    inspiration_images: list[str]
    inspiration_text: str | None
    categories: dict[str, int]
    budget: Decimal
    size: str
    confirmed_style: StyleProfile  # Optional entry point for controlled evaluation.

    # Style Curator
    positive_images: list[str]
    negative_images: list[str]
    taste_profile: str
    style_confirmed: bool
    suggested_images: list[InspirationImage]
    reviewed_image_urls: set[str]
    removed_items: list[CartItem]
    removed_item_ids: set[str]

    # Shopping
    cart: list[CartItem]
    rejected_item_ids: set[str]
    unavailable_item_ids: set[str]
    appealed_item_ids: set[str]
    current_proposal: Proposal | None
    current_decision: CriticDecision | None
    current_appeal: Appeal | None
    appeal_used: bool
    last_rejection_reason: str | None
    stop_reason: str | None
    proposed_count: int
    user_action: str
    interactions: list[Interaction]

    # Elapsed time and token usage
    loop_started_at: float
    window_started_at: float
    window_start_tokens: int
    tokens_used: int
    usage: ModelUsage
    shopping_seconds: float

    # Purchaser
    checkout_session_id: str
    retailer_carts: dict[str, RetailerCart]
    checkout_links: list[str]
    checkout_result: CheckoutResult


def constraints_from(state: FashionState) -> ShoppingConstraints:
    return ShoppingConstraints(categories=state["categories"], budget=state["budget"], size=state["size"])


def style_from(state: FashionState) -> StyleProfile:
    return StyleProfile(
        taste_profile=state["taste_profile"],
        positive_images=state["positive_images"],
        negative_images=state["negative_images"],
    )


def record_proposal(product: Product) -> Interaction:
    return Interaction(sender="shopper", recipient="critic", event="proposal",
                       product_id=product.id, product=product)
