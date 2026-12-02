from llm import ImageInput, ModelSession, style_images
from schemas import Appeal, CartItem, CriticDecision, Name, Proposal, Record, ShoppingConstraints, StyleProfile
from tools.constraints import candidate_issue, cart_total, remaining_budget


class BudgetTrim(Record):
    remove_ids: list[Name]


def judge(
    model: ModelSession,
    style: StyleProfile,
    constraints: ShoppingConstraints,
    cart: list[CartItem],
    proposal: Proposal,
    appeal: Appeal | None = None,
    previous_rejection_reason: str | None = None,
) -> CriticDecision:
    product = proposal.product
    issue = candidate_issue(product, cart, constraints)
    if issue:
        return CriticDecision(approved=False, reason=issue)
    return model.ask(
        "critic_appeal" if appeal else "critic_judge",
        "Judge strictly. Approve only a strong match supported by the taste profile and positive "
        "references. Reject weaker matches and conflicts with negative references. Give a short "
        "specific reason. On appeal, address the argument and render a final decision.",
        {
            "taste_profile": style.taste_profile,
            "constraints": constraints.model_dump(mode="json"),
            "remaining_budget": str(remaining_budget(constraints.budget, cart)),
            "product": product.model_dump(mode="json", exclude={"image_urls"}),
            "proposal_rationale": proposal.rationale,
            "previous_rejection_reason": previous_rejection_reason,
            "appeal": appeal.argument if appeal else None,
        },
        style_images(style) + [ImageInput(url, "proposed product") for url in product.image_urls],
        CriticDecision,
    )


def trim(
    model: ModelSession, style: StyleProfile, constraints: ShoppingConstraints, cart: list[CartItem]
) -> list[CartItem]:
    proposed = model.ask(
        "critic_trim",
        "Return IDs of items to remove to bring the verified cart within budget. "
        "Keep strong style matches and preserve as much requested category coverage as possible.",
        {
            "taste_profile": style.taste_profile,
            "constraints": constraints.model_dump(mode="json"),
            "cart_total": str(cart_total(cart)),
            "products": [item.product.model_dump(mode="json", exclude={"image_urls"}) for item in cart],
        },
        style_images(style) + [ImageInput(url, f"cart product {item.product.id}")
                               for item in cart for url in item.product.image_urls[:1]],
        BudgetTrim,
    )
    removal_ids = set(proposed.remove_ids)
    kept = [item for item in cart if item.product.id not in removal_ids]
    if len(kept) == len(cart) and kept:
        # Force progress if the model returns no usable IDs.
        highest_priced = max(kept, key=lambda item: item.product.price)
        kept.remove(highest_priced)
    return kept
