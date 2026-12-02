from dataclasses import dataclass
from typing import Any

from llm import ImageInput, ModelSession, style_images
from schemas import Appeal, CartItem, Name, Product, Proposal, Record, ShoppingConstraints, StyleProfile
from tools.constraints import candidate_issue, missing_categories, proposal_allowed, remaining_budget, size_available
from tools.product_search import ProductQuery, ProductSearchTool


class ProductChoice(Record):
    product_id: Name | None
    rationale: Name


class AppealChoice(Record):
    argument: Name | None


@dataclass(frozen=True)
class ShopperTurn:
    proposal: Proposal | None = None
    unavailable_id: str | None = None
    stop_reason: str | None = None


def shopping_context(
    style: StyleProfile, constraints: ShoppingConstraints, cart: list[CartItem]
) -> dict[str, Any]:
    return {
        "taste_profile": style.taste_profile,
        "constraints": constraints.model_dump(mode="json"),
        "missing_categories": missing_categories(constraints.categories, cart),
        "remaining_budget": str(remaining_budget(constraints.budget, cart)),
    }


def collect_candidates(
    tool: ProductSearchTool,
    style: StyleProfile,
    constraints: ShoppingConstraints,
    cart: list[CartItem],
    excluded: set[str],
) -> tuple[list[Product], str]:
    excluded_ids = frozenset(excluded | {item.product.id for item in cart})
    remaining = remaining_budget(constraints.budget, cart)
    missing = missing_categories(constraints.categories, cart)
    candidates: dict[str, Product] = {}
    for category in missing:
        query = ProductQuery(category, style.taste_profile, constraints.size, remaining, excluded_ids)
        for product in tool.search(query):
            if product.category == category and product.id not in excluded_ids:
                if not candidate_issue(product, cart, constraints):
                    candidates[product.id] = product
    if candidates:
        return list(candidates.values()), "no_match"

    for category in missing:
        query = ProductQuery(category, style.taste_profile, constraints.size, exclude_ids=excluded_ids)
        if any(product.category == category and product.id not in excluded_ids and
               size_available(product, constraints.size) and product.price > remaining
               for product in tool.search(query)):
            return [], "budget_full"
    return [], "catalog_exhausted"


def choose_product(
    model: ModelSession,
    task: str,
    instructions: str,
    style: StyleProfile,
    context: dict[str, Any],
    candidates: list[Product],
) -> ProductChoice:
    images = [
        ImageInput(url, f"candidate {product.id}")
        for product in candidates
        for url in product.image_urls[:1]
    ]
    return model.ask(
        task, instructions,
        {**context, "candidates": [product.model_dump(mode="json", exclude={"image_urls"})
                                  for product in candidates]},
        style_images(style) + images, ProductChoice,
    )


def propose(
    model: ModelSession,
    tool: ProductSearchTool,
    style: StyleProfile,
    constraints: ShoppingConstraints,
    cart: list[CartItem],
    excluded: set[str],
    last_rejection_reason: str | None,
) -> ShopperTurn:
    candidates, stop_reason = collect_candidates(tool, style, constraints, cart, excluded)
    if not candidates:
        return ShopperTurn(stop_reason=stop_reason)
    choice = choose_product(
        model, "shopper_propose",
        "Explore loosely. Choose one plausible style match, including creative stretches. "
        "The Critic will judge it strictly. Consider the latest rejection reason when present. "
        "Return one candidate ID or null if none is plausible.",
        style,
        {**shopping_context(style, constraints, cart), "last_rejection_reason": last_rejection_reason},
        candidates,
    )
    if choice.product_id is None:
        return ShopperTurn(stop_reason="no_match")
    if choice.product_id not in {candidate.id for candidate in candidates}:
        raise ValueError("The Shopper returned an ID outside the candidate list.")
    product = tool.get_product_details(choice.product_id)
    if product is None or product.id != choice.product_id or not proposal_allowed(product.id, cart, excluded):
        return ShopperTurn(unavailable_id=choice.product_id)
    return ShopperTurn(proposal=Proposal(product=product, rationale=choice.rationale))


def consider_appeal(
    model: ModelSession,
    style: StyleProfile,
    constraints: ShoppingConstraints,
    cart: list[CartItem],
    proposal: Proposal,
    reason: str,
) -> Appeal | None:
    product = proposal.product
    response = model.ask(
        "shopper_appeal",
        "Appeal only if the item is an exceptional fit and the Critic made a substantial mistake. "
        "Give a short argument addressing the rejection reason, or return a null argument.",
        {
            **shopping_context(style, constraints, cart),
            "product": product.model_dump(mode="json", exclude={"image_urls"}),
            "rejection_reason": reason,
        },
        style_images(style) + [ImageInput(url, "proposed product") for url in product.image_urls],
        AppealChoice,
    )
    if response.argument is None:
        return None
    return Appeal(product_id=product.id, argument=response.argument)
