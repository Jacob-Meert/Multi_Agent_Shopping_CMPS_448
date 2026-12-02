"""Keep each store's real cart matching the app's cart, which is the source of truth."""

from hashlib import sha256

from fashion.core.schemas import CartItem, RetailerCart
from fashion.core.state import FashionState
from fashion.providers.carts import CartToolError, RetailerCartTool


def _ids(items: list[CartItem]) -> set[str]:
    return {item.product.id for item in items}


def sync_carts(tool: RetailerCartTool, state: FashionState) -> FashionState:
    """Create or update only the stores that differ. Failed stores are reported and retried on the next sync."""
    wanted: dict[str, list[CartItem]] = {retailer: [] for retailer in state["retailer_carts"]}
    for item in state["cart"]:
        wanted.setdefault(item.product.retailer, []).append(item)
    carts: dict[str, RetailerCart] = dict(state["retailer_carts"])
    unsynced = []
    for retailer, items in wanted.items():
        existing = carts.get(retailer)
        if existing and _ids(existing.items) == _ids(items):
            continue
        try:
            if existing:
                carts[retailer] = tool.update_cart(existing, items)
            else:
                key = sha256(repr((state["checkout_session_id"], retailer, sorted(_ids(items)))).encode()).hexdigest()
                carts[retailer] = tool.create_cart(retailer, items, idempotency_key=key)
            if _ids(carts[retailer].items) != _ids(items):
                unsynced.append(retailer)
        except CartToolError:
            unsynced.append(retailer)
    return {"retailer_carts": carts, "unsynced_stores": unsynced}
