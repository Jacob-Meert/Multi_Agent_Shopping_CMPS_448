from typing import Protocol
from urllib.parse import urlencode

from fashion.core.schemas import CartItem, RetailerCart, Verification
from fashion.providers.products import ProductSearchTool


class VerificationTool(Protocol):
    def verify_item(self, item: CartItem) -> Verification:
        """Return current product details and whether the requested variant is cartable."""
        ...


class RetailerCartTool(Protocol):
    simulated: bool

    def create_cart(
        self, retailer: str, items: list[CartItem], *, idempotency_key: str
    ) -> RetailerCart:
        """Create one cart containing these exact items. Honor the idempotency key on retries."""
        ...

    def get_checkout_link(self, cart: RetailerCart) -> str:
        ...


class CartToolError(RuntimeError):
    """Expected retailer failure while creating a cart or fetching a link."""


class SimulatedCartTool:
    simulated = True

    def __init__(self, products: ProductSearchTool) -> None:
        self.products = products

    def verify_item(self, item: CartItem) -> Verification:
        product = self.products.get_product_details(item.product.id)
        return Verification(product=product, can_add=product is not None and item.size in product.sizes)

    def create_cart(
        self, retailer: str, items: list[CartItem], *, idempotency_key: str
    ) -> RetailerCart:
        return RetailerCart(id=idempotency_key, retailer=retailer, items=items, simulated=True)

    def get_checkout_link(self, cart: RetailerCart) -> str:
        return "/demo-checkout?" + urlencode({"retailer": cart.retailer})
