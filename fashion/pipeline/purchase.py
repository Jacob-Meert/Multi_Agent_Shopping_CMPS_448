from collections import Counter
from collections.abc import Iterable
from decimal import Decimal

from fashion.agents.base import CriticAgent
from fashion.models.base import ModelSession
from fashion.core.schemas import CartItem, CheckoutResult, Interaction, ShoppingConstraints
from fashion.core.state import FashionState, constraints_from, style_from
from fashion.pipeline.carts import sync_carts
from fashion.providers.carts import RetailerCartTool, VerificationTool
from fashion.core.rules import cart_total, size_available


def verify(
    tool: VerificationTool, constraints: ShoppingConstraints, cart: Iterable[CartItem]
) -> list[CartItem]:
    verified: list[CartItem] = []
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    for item in cart:
        if item.product.id in seen or not size_available(item.product, item.size):
            continue
        result = tool.verify_item(item)
        product = result.product
        if not result.can_add or product is None or product.id != item.product.id:
            continue
        if product.category != item.product.category or not size_available(product, item.size):
            continue
        if counts[product.category] >= constraints.categories.get(product.category, 0):
            continue
        verified.append(CartItem(product=product, size=item.size, appearance=item.appearance))
        counts[product.category] += 1
        seen.add(product.id)
    return verified


def checkout(tool: RetailerCartTool, synced: FashionState) -> CheckoutResult:
    """Links for every store whose cart matches the app's cart."""
    failed = synced["unsynced_stores"]
    result = CheckoutResult(simulated=tool.simulated, unavailable_retailers=sorted(failed))
    carts = {name: cart for name, cart in synced["retailer_carts"].items() if cart.items and name not in failed}
    for retailer in sorted(carts, key=lambda name: (-len(carts[name].items), name)):
        result.retailer_carts[retailer] = carts[retailer]
        result.warnings += [f"{retailer}: {warning}" for warning in carts[retailer].warnings]
        result.checkout_links[retailer] = tool.get_checkout_link(carts[retailer])
    return result


def trim_highest_price(cart: list[CartItem], budget: Decimal | None) -> list[CartItem]:
    """Drop the highest-priced items first, with a stable tie-break by product ID."""
    kept = cart.copy()
    while budget is not None and cart_total(kept) > budget:
        kept.remove(max(kept, key=lambda item: (item.product.price, item.product.id)))
    return kept


def run_purchase(state: FashionState, session: ModelSession, *, critic: CriticAgent,
                 verification: VerificationTool, retailer_carts: RetailerCartTool,
                 deterministic_trim: bool = False) -> FashionState:
    """The Curator's purchase tool: verify items, have the Critic trim to budget, sync store carts."""
    constraints, style = constraints_from(state), style_from(state)
    interactions = list(state["interactions"])
    cart = verify(verification, constraints, state["cart"])
    if deterministic_trim:
        trimmed = trim_highest_price(cart, constraints.budget)
        if len(trimmed) < len(cart):
            interactions.append(Interaction(sender="system", recipient="curator", event="budget_trim",
                                            detail=str(len(cart) - len(trimmed))))
        cart = trimmed
    while constraints.budget is not None and cart_total(cart) > constraints.budget:
        kept = {item.product.id for item in critic.trim(session, style, constraints, cart)}
        trimmed = [item for item in cart if item.product.id in kept]  # a trim may only remove items
        if len(trimmed) == len(cart):
            raise ValueError("The Critic must remove at least one item from an over-budget cart.")
        interactions += [
            Interaction(sender="curator", recipient="critic", event="budget_overflow"),
            Interaction(sender="critic", recipient="curator", event="budget_trim",
                        detail=str(len(cart) - len(trimmed))),
        ]
        cart = trimmed
    synced = sync_carts(retailer_carts, {**state, "cart": cart})
    result = checkout(retailer_carts, synced)
    interactions.append(Interaction(sender="curator", recipient="user", event="checkout_prepared"))
    return {**synced, "cart": cart, "checkout_result": result, "interactions": interactions}
