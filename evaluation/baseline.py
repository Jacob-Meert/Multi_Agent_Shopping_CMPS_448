from dataclasses import dataclass
from time import monotonic

from fashion.agents.shopper import choose_product, collect_candidates, shopping_context
from fashion.core.config import Settings
from fashion.models.base import ModelSession, ModelUsage, MultimodalModel
from fashion.core.schemas import CartItem, Interaction, StyleProfile, UserInput
from fashion.pipeline import purchase
from fashion.providers.carts import SimulatedCartTool
from fashion.core.rules import candidate_issue, cart_total, cutoff_reason, missing_categories
from fashion.providers.products import ProductSearchTool


@dataclass
class RecommendationRun:
    recommendations: list[CartItem]
    final_cart: list[CartItem]
    elapsed_seconds: float
    usage: ModelUsage
    interactions: list[Interaction]


def run_baseline(
    user: UserInput,
    style: StyleProfile,
    products: ProductSearchTool,
    model: MultimodalModel,
    settings: Settings,
) -> RecommendationRun:
    """One agent selects recommendations using the same style, search constraints, and model."""
    started = monotonic()
    session = ModelSession(model, settings)
    cart: list[CartItem] = []
    excluded: set[str] = set()
    interactions: list[Interaction] = []
    constraints = user.constraints()
    for turn in range(settings.max_proposals_per_window):
        if not missing_categories(user.categories, cart):
            break
        if cutoff_reason(settings, monotonic() - started, session.usage.total_tokens, turn):
            break
        candidates, _ = collect_candidates(products, style, constraints, cart, excluded, style.taste_profile)
        if not candidates:
            break
        choice = choose_product(
            session, "baseline_select",
            "Interpret the confirmed style. Choose one recommendation that fits it and fills the "
            "shopping request, or return null when none is suitable. Return a candidate ID.",
            shopping_context(style, constraints, cart), candidates,
        )
        if choice.product_id is None:
            break
        if choice.product_id not in {product.id for product in candidates}:
            raise ValueError("The baseline returned an ID outside the candidate list.")
        excluded.add(choice.product_id)
        product = products.get_product_details(choice.product_id)
        if product is None or product.id != choice.product_id or candidate_issue(product, cart, constraints):
            continue
        cart.append(CartItem(product=product, size=user.size))
        interactions.append(Interaction(sender="baseline", recipient="user", event="recommendation",
                                        product_id=product.id, detail=choice.rationale))

    final_cart = purchase.verify(SimulatedCartTool(products), constraints, cart)
    while user.budget is not None and cart_total(final_cart) > user.budget:
        final_cart.remove(max(final_cart, key=lambda item: item.product.price))
    return RecommendationRun(cart, final_cart, monotonic() - started, session.usage, interactions)
