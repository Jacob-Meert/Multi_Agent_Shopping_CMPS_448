from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from typing import TypeVar

from fashion.core.config import Settings
from fashion.core.schemas import CartItem, Product, ShoppingConstraints, normalize_size


Item = TypeVar("Item")


def cart_total(cart: Iterable[CartItem]) -> Decimal:
    return sum((item.product.price for item in cart), Decimal("0.00"))


def remaining_budget(budget: Decimal | None, cart: Iterable[CartItem]) -> Decimal | None:
    return None if budget is None else budget - cart_total(cart)


def missing_categories(requested: dict[str, int], cart: Iterable[CartItem]) -> dict[str, int]:
    counts = Counter(item.product.category for item in cart)
    return {category: count - counts[category] for category, count in requested.items()
            if counts[category] < count}


def fulfilled_quantity(requested: dict[str, int], cart: Iterable[CartItem]) -> int:
    return sum(requested.values()) - sum(missing_categories(requested, cart).values())


def size_available(product: Product, size: str | None) -> bool:
    return size is None or normalize_size(size) in product.sizes


def proposal_allowed(product_id: str, cart: Iterable[CartItem], rejected: set[str]) -> bool:
    return product_id not in rejected and all(item.product.id != product_id for item in cart)


def can_appeal(product_id: str, appealed: set[str]) -> bool:
    return product_id not in appealed


def append_fifo(existing: list[Item], additions: Iterable[Item], limit: int) -> list[Item]:
    return (existing + list(additions))[-limit:] if limit else []


def candidate_issue(product: Product, cart: list[CartItem], constraints: ShoppingConstraints) -> str | None:
    if product.category not in missing_categories(constraints.categories, cart):
        return "The requested quantity for this category is already filled or the category was not requested."
    if not size_available(product, constraints.size):
        return "The requested letter size is unavailable."
    remaining = remaining_budget(constraints.budget, cart)
    if remaining is not None and product.price > remaining:
        return "The item costs more than the remaining budget."
    return None


def cutoff_reason(settings: Settings, elapsed: float, tokens: int, proposals: int) -> str | None:
    if settings.shopping_time_seconds is not None and elapsed >= settings.shopping_time_seconds:
        return "time_cutoff"
    if settings.shopping_token_limit is not None and tokens >= settings.shopping_token_limit:
        return "token_cutoff"
    if proposals >= settings.max_proposals_per_window:
        return "proposal_limit"
    return None
