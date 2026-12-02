from collections import Counter
from collections.abc import Iterable
from hashlib import sha256

from fashion.agents.base import CriticAgent
from fashion.models.base import ModelSession
from fashion.core.schemas import CartItem, CheckoutResult, Interaction, ShoppingConstraints
from fashion.core.state import FashionState, constraints_from, style_from
from fashion.providers.carts import CartToolError, RetailerCartTool, VerificationTool
from fashion.core.rules import cart_total, size_available


def verify(
    tool: VerificationTool, constraints: ShoppingConstraints, cart: Iterable[CartItem]
) -> list[CartItem]:
    verified: list[CartItem] = []
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    for item in cart:
        if item.product.id in seen or item.size != constraints.size:
            continue
        result = tool.verify_item(item)
        product = result.product
        if not result.can_add or product is None or product.id != item.product.id:
            continue
        if product.category != item.product.category or not size_available(product, constraints.size):
            continue
        if counts[product.category] >= constraints.categories.get(product.category, 0):
            continue
        verified.append(CartItem(product=product, size=constraints.size, appearance=item.appearance))
        counts[product.category] += 1
        seen.add(product.id)
    return verified


def checkout(
    tool: RetailerCartTool,
    constraints: ShoppingConstraints,
    cart: list[CartItem],
    session_id: str,
) -> CheckoutResult:
    if cart_total(cart) > constraints.budget:
        raise ValueError("Checkout requires a verified cart within budget.")
    groups: dict[str, list[CartItem]] = {}
    for item in cart:
        groups.setdefault(item.product.retailer, []).append(item)
    result = CheckoutResult(simulated=tool.simulated)
    for retailer in sorted(groups, key=lambda name: (-len(groups[name]), name)):
        items = groups[retailer]
        cart_key = sha256(repr((session_id, retailer, [(item.product.id, item.size)
                                                      for item in items])).encode()).hexdigest()
        try:
            retailer_cart = tool.create_cart(retailer, items, idempotency_key=cart_key)
            result.retailer_carts[retailer] = retailer_cart
            result.checkout_links[retailer] = tool.get_checkout_link(retailer_cart)
        except CartToolError:
            result.unavailable_retailers.append(retailer)
    return result


def run_purchase(state: FashionState, session: ModelSession, *, critic: CriticAgent,
                 verification: VerificationTool, retailer_carts: RetailerCartTool) -> FashionState:
    """The Curator's purchase tool: verify items, have the Critic trim to budget, load retailer carts."""
    constraints, style = constraints_from(state), style_from(state)
    interactions = list(state["interactions"])
    cart = verify(verification, constraints, state["cart"])
    while cart_total(cart) > constraints.budget:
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
    result = checkout(retailer_carts, constraints, cart, state["checkout_session_id"])
    interactions.append(Interaction(sender="curator", recipient="user", event="checkout_prepared"))
    return {"cart": cart, "checkout_result": result, "interactions": interactions}
