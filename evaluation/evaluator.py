from collections import Counter
from dataclasses import dataclass
from typing import Literal

from evaluation.baseline import RecommendationRun
from fashion.models.base import ImageInput, ModelSession, style_text
from fashion.core.schemas import CartItem, Interaction, Name, Product, Record, StyleProfile, UserInput
from fashion.core.rules import cart_total, fulfilled_quantity, size_available
from fashion.providers.products import ProductSearchTool


class EvaluationProfile(Record):
    id: Name
    user: UserInput
    style: StyleProfile
    preferred: list[Name]
    disliked: list[Name]


class ProductAssessment(Record):
    relevance: Literal[1, 2, 3, 4, 5]
    violated_rule: Name | None
    justification: Name


class Rating(ProductAssessment):
    violated_rule: Name | None = None
    suitable: bool
    violates_preference: bool


class IndependentEvaluator:
    def __init__(self, session: ModelSession, profile: EvaluationProfile, *, inspect_product_images: bool = True,
                 cache: dict[str, Rating] | None = None) -> None:
        self.cache = {} if cache is None else cache
        self.session = session
        self.profile = profile
        self.restrictions = {rule.casefold(): rule for rule in profile.disliked}
        self.inspect_product_images = inspect_product_images

    def assess(self, product: Product) -> Rating:
        key = product.model_dump_json()
        if key not in self.cache:
            images = [ImageInput(url, "item under review") for url in product.image_urls] if self.inspect_product_images else []
            assessment = self.session.ask(
                "evaluate_recommendation",
                "Assess this item independently against the confirmed style and reference criteria. "
                "Rate style relevance from 1 (conflicting), 2 (weak), 3 (mixed), 4 (strong), "
                "to 5 (exceptional). Apply style preferences to the relevant garment type. "
                "Missing a preferred feature can lower relevance. For violated_rule, copy one "
                "entry verbatim from the disliked list only if the item contains that feature. "
                "Return null when no listed restriction is broken or disliked is empty. "
                "Give a short justification based on the product evidence.",
                {
                    "style": style_text(self.profile.style),
                    "preferred": self.profile.preferred,
                    "disliked": self.profile.disliked,
                    "product": product.model_dump(mode="json", exclude={"image_urls"}),
                },
                images,
                ProductAssessment,
            )
            violated_rule = self.restrictions.get((assessment.violated_rule or "").casefold())
            justification = assessment.justification
            if assessment.violated_rule and violated_rule is None:
                justification += " The cited restriction was absent from the profile's disliked list."
            self.cache[key] = Rating(
                relevance=assessment.relevance,
                violated_rule=violated_rule,
                justification=justification,
                suitable=assessment.relevance >= 4 and violated_rule is None,
                violates_preference=violated_rule is not None,
            )
        return self.cache[key]


@dataclass(frozen=True)
class Measurement:
    numerator: float
    denominator: int
    scale: float = 100.0

    @property
    def value(self) -> float | None:
        if not self.denominator:
            return None
        return self.scale * self.numerator / self.denominator


def quality(ratings: list[Rating]) -> dict[str, Measurement]:
    return {
        "suitability_among_recommendations": Measurement(sum(item.suitable for item in ratings), len(ratings)),
        "style_relevance": Measurement(sum(item.relevance for item in ratings), len(ratings), 1),
        "preference_violation_rate": Measurement(sum(item.violates_preference for item in ratings), len(ratings)),
    }


def request_success(requested: dict[str, int], cart: list[CartItem], ratings: list[Rating]) -> Measurement:
    suitable = {item.product.id: item for item, rating in zip(cart, ratings, strict=True) if rating.suitable}
    return Measurement(fulfilled_quantity(requested, suitable.values()), sum(requested.values()))


def objective(
    cart: list[CartItem], user: UserInput, source: ProductSearchTool
) -> dict[str, Measurement]:
    def valid(product: Product) -> bool:
        authoritative = source.get_product_details(product.id)
        if authoritative is None:
            return False
        # The ordering of available sizes and media is provider-dependent.
        compare = {"sizes", "image_urls"}
        return (
            product.model_dump(exclude=compare) == authoritative.model_dump(exclude=compare)
            and set(product.sizes) == set(authoritative.sizes)
            and set(product.image_urls) == set(authoritative.image_urls)
        )

    return {
        "category_fulfillment_rate": Measurement(fulfilled_quantity(user.categories, cart),
                                                  sum(user.categories.values())),
        "budget_compliance": Measurement(int(user.budget is None or cart_total(cart) <= user.budget), 1),
        "size_compliance": Measurement(sum(item.size == user.size and size_available(item.product, user.size)
                                           for item in cart), len(cart)),
        "product_validity": Measurement(sum(valid(item.product) for item in cart), len(cart)),
    }


def collaboration(events: list[Interaction], evaluator: IndependentEvaluator) -> dict[str, Measurement]:
    counts = Counter(event.event for event in events)
    decisions: dict[str, bool] = {}
    for event in events:
        if event.event in {"approved", "rejected", "appeal_approved", "appeal_rejected"} and event.product_id:
            decisions[event.product_id] = event.event in {"approved", "appeal_approved"}
    groups: dict[bool, list[Rating]] = {True: [], False: []}
    for event in events:
        if event.event == "proposal" and event.product and event.product.id in decisions:
            groups[decisions[event.product.id]].append(evaluator.assess(event.product))
    return {
        "critic_rejection_rate": Measurement(counts["rejected"], counts["approved"] + counts["rejected"]),
        "appeal_success_rate": Measurement(counts["appeal_approved"], counts["appeal"]),
        "critic_approved_suitability": quality(groups[True])["suitability_among_recommendations"],
        "critic_rejected_suitability": quality(groups[False])["suitability_among_recommendations"],
    }


def performance(run: RecommendationRun) -> dict[str, Measurement]:
    return {
        "execution_seconds": Measurement(run.elapsed_seconds, 1, 1),
        "token_usage": Measurement(run.usage.total_tokens, int(run.usage.tokens_complete), 1),
        "api_cost": Measurement(run.usage.api_cost or 0.0, int(run.usage.api_cost is not None), 1),
        "model_calls": Measurement(run.usage.model_calls, 1, 1),
        "agent_interactions": Measurement(len(run.interactions), 1, 1),
    }
