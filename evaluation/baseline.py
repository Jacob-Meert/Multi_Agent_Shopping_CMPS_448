from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic

from fashion.agents.shopper import choose_product, collect_candidates, shopping_context
from fashion.core.config import Settings
from fashion.models.base import ModelSession, ModelUsage, MultimodalModel
from fashion.models.vision import view_product
from fashion.core.schemas import CartItem, Interaction, StyleProfile, UserInput
from fashion.pipeline import purchase
from fashion.providers.carts import SimulatedCartTool
from fashion.core.rules import candidate_issue, missing_categories
from fashion.providers.products import ProductSearchTool


@dataclass
class RecommendationRun:
    recommendations: list[CartItem]
    final_cart: list[CartItem]
    elapsed_seconds: float
    usage: ModelUsage
    interactions: list[Interaction]
    attempts: int
    stop_reason: str


def run_baseline(
    user: UserInput,
    style: StyleProfile,
    products: ProductSearchTool,
    model: MultimodalModel,
    settings: Settings,
    *,
    search_keywords: Mapping[str, str] | None = None,
    inspect_product_images: bool = True,
) -> RecommendationRun:
    """One agent selects recommendations using the same style, search constraints, and model."""
    started = monotonic()
    session = ModelSession(model, settings)
    cart: list[CartItem] = []
    excluded: set[str] = set()
    interactions: list[Interaction] = []
    constraints = user.constraints()
    if search_keywords is None:
        search_keywords = {category: style.taste_profile for category in user.categories}
    attempts = 0
    stop_reason = "categories_filled"
    while missing_categories(user.categories, cart):
        if attempts >= settings.max_proposals_per_trip:
            stop_reason = "attempts_used"
            break
        attempts += 1
        candidates, search_stop = collect_candidates(products, style, constraints, cart, excluded, search_keywords)
        if not candidates:
            stop_reason = search_stop
            break
        choice = choose_product(
            session, "baseline_select",
            "Interpret the confirmed style. Choose one recommendation that fits it and fills the "
            "shopping request, or return null when none is suitable. Return a candidate ID.",
            shopping_context(style, constraints, cart), candidates,
        )
        if choice.product_id is None:
            stop_reason = "no_match"
            break
        if choice.product_id not in {product.id for product in candidates}:
            raise ValueError("The baseline returned an ID outside the candidate list.")
        excluded.add(choice.product_id)
        product = products.get_product_details(choice.product_id)
        if product is None or product.id != choice.product_id or candidate_issue(product, cart, constraints):
            continue
        appearance = ""
        if inspect_product_images:
            view = view_product(session, product, style, user.request, events=interactions, actor="baseline")
            if not view.promising or view.description is None:
                continue
            appearance = view.description.render()
        cart.append(CartItem(product=product, size=user.size, appearance=appearance))
        interactions.append(Interaction(sender="baseline", recipient="user", event="recommendation",
                                        product_id=product.id, detail=choice.rationale))

    final_cart = purchase.verify(SimulatedCartTool(products), constraints, cart)
    final_cart = purchase.trim_highest_price(final_cart, user.budget)
    return RecommendationRun(cart, final_cart, monotonic() - started, session.usage, interactions, attempts, stop_reason)
