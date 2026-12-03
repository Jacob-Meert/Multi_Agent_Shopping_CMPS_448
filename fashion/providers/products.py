import json
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from pydantic import TypeAdapter

from fashion.core.schemas import Product


class ProductSearchError(RuntimeError):
    """The product source could not answer."""


@dataclass(frozen=True)
class ProductQuery:
    category: str
    keywords: str
    size: str | None
    max_price: Decimal | None = None
    exclude_ids: frozenset[str] = frozenset()
    limit: int = 8
    # Live-store filters, from the vocabulary in shop_keywords.txt. The offline catalog ignores them.
    store_category: str | None = None  # narrower than category, e.g. t-shirt for a shirt slot
    colors: tuple[str, ...] = ()
    genders: tuple[str, ...] = ()
    intent: str = ""  # the user's request in their own words, used by the store for ranking


class ProductSearchTool(Protocol):
    def search(self, query: ProductQuery) -> list[Product]:
        """Return distinct matching products, within the query limit and excluding its IDs."""
        ...

    def get_product_details(self, product_id: str) -> Product | None:
        """Return current product details, or None for an unavailable ID."""
        ...


class CatalogProductSearch:
    """Offline adapter for a small fixture or a team's fixed JSON catalog."""

    def __init__(self, products: Iterable[Product]) -> None:
        self.products: dict[str, Product] = {}
        for product in products:
            if product.id in self.products:
                raise ValueError(f"Duplicate catalog product ID {product.id!r}.")
            self.products[product.id] = product

    @classmethod
    def from_json(cls, path: Path) -> "CatalogProductSearch":
        products = TypeAdapter(list[Product]).validate_python(json.loads(path.read_text(encoding="utf-8")))
        return cls(products)

    def search(self, query: ProductQuery) -> list[Product]:
        words = set(query.keywords.lower().split())

        def relevance(product: Product) -> int:
            text = f"{product.name} {product.description}".lower()
            return sum(word in text for word in words)

        candidates = [
            product for product in self.products.values()
            if product.category == query.category
            and (query.size is None or query.size in product.sizes)
            and product.id not in query.exclude_ids
            and (query.max_price is None or product.price <= query.max_price)
        ]
        return sorted(candidates, key=relevance, reverse=True)[:query.limit]

    def get_product_details(self, product_id: str) -> Product | None:
        return self.products.get(product_id)
