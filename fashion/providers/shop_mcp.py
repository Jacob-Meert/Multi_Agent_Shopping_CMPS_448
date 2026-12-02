"""Shop MCP adapter (owner: Kas). Not implemented yet.

Fills three provider contracts so it can replace the mock catalog and simulated carts:
`ProductSearchTool` (products.py), and `VerificationTool` + `RetailerCartTool` (carts.py).
Wire it in where the graph is built; see `fashion/demo.py` for the mock wiring.
"""

from fashion.core.schemas import CartItem, Product, RetailerCart, Verification
from fashion.providers.products import ProductQuery


class ShopMCPTool:
    simulated = False

    def search(self, query: ProductQuery) -> list[Product]:
        raise NotImplementedError

    def get_product_details(self, product_id: str) -> Product | None:
        raise NotImplementedError

    def verify_item(self, item: CartItem) -> Verification:
        raise NotImplementedError

    def create_cart(
        self, retailer: str, items: list[CartItem], *, idempotency_key: str
    ) -> RetailerCart:
        raise NotImplementedError

    def get_checkout_link(self, cart: RetailerCart) -> str:
        raise NotImplementedError
