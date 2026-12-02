from collections import Counter
from collections.abc import Iterable
from hashlib import sha256

from llm import ModelSession
from schemas import CartItem, CheckoutResult, Name, Record, ShoppingConstraints
from tools.cart import CartToolError, RetailerCartTool, VerificationTool
from tools.constraints import cart_total, size_available


class CheckoutOrder(Record):
    retailers: list[Name]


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
        verified.append(CartItem(product=product, size=constraints.size))
        counts[product.category] += 1
        seen.add(product.id)
    return verified


def checkout(
    model: ModelSession,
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
    if not groups:
        return result
    order = model.ask(
        "purchaser_checkout",
        "Order the existing retailer groups for display by descending item count, "
        "breaking ties alphabetically. Return the retailer names as provided.",
        {
            "constraints": constraints.model_dump(mode="json"),
            "retailer_item_counts": {retailer: len(items) for retailer, items in groups.items()},
        },
        [], CheckoutOrder,
    ).retailers
    for retailer in dict.fromkeys([name for name in order if name in groups] + list(groups)):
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
