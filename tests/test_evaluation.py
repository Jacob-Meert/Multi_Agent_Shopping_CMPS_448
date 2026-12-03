from decimal import Decimal

import pytest

from fashion.core.config import Settings
from fashion.demo import MockModel, mock_catalog
from evaluation.evaluate import run_comparison
from evaluation.evaluator import EvaluationProfile, IndependentEvaluator, Rating, objective, quality
from fashion.core.schemas import CartItem, StyleProfile, StyleReference, UserInput
from fashion.models.base import ModelSession


def test_quality_metrics_and_empty_recommendations():
    ratings = [
        Rating(suitable=True, relevance=5, violates_preference=False, justification="Strong match"),
        Rating(suitable=False, relevance=2, violates_preference=True, violated_rule="loud logo",
               justification="Logo conflict"),
    ]
    metrics = {key: metric.value for key, metric in quality(ratings).items()}
    assert metrics == {"recommendation_success_rate": 50.0, "style_relevance": 3.5,
                       "preference_violation_rate": 50.0}
    assert quality([])["recommendation_success_rate"].value is None


@pytest.mark.parametrize(("disliked", "cited_rule", "relevance", "verified_rule", "suitable"), [
    ([], "loud logo", 3, None, False),
    (["drawstrings"], "loud logo", 4, None, True),
    (["loud logo"], "LOUD LOGO", 4, "loud logo", False),
    (["loud logo"], None, 4, None, True),
])
def test_evaluator_counts_only_cited_profile_restrictions(disliked, cited_rule, relevance, verified_rule, suitable):
    class FixedAssessment(MockModel):
        def _respond(self, task, context):
            assert task == "evaluate_recommendation"
            return {"relevance": relevance, "violated_rule": cited_rule, "justification": "Catalog-based assessment."}

    profile = EvaluationProfile(
        id="explicit-restrictions",
        user=UserInput(inspiration_text="Simple streetwear", categories={"top": 1}, budget="40", size="M"),
        style=StyleProfile(taste_profile="Simple streetwear"), preferred=["plain front"], disliked=disliked,
    )
    evaluator = IndependentEvaluator(ModelSession(FixedAssessment(), Settings()), profile, inspect_product_images=False)
    rating = evaluator.assess(mock_catalog().get_product_details("mock-logo"))
    assert rating.relevance == relevance
    assert rating.violated_rule == verified_rule
    assert rating.violates_preference is (verified_rule is not None)
    assert rating.suitable is suitable


def test_objective_metrics_track_overflow_wrong_size_and_stale_details():
    source = mock_catalog()
    user = UserInput(inspiration_text="Clean lines", categories={"top": 1, "pants": 1}, budget="60", size="M")
    top = source.get_product_details("mock-knit")
    stale = source.get_product_details("mock-linen").model_copy(update={"price": Decimal("100")})
    cart = [CartItem(product=top, size="M"), CartItem(product=stale, size="L")]
    result = {key: metric.value for key, metric in objective(cart, user, source).items()}
    assert result == {"category_fulfillment_rate": 50.0, "budget_compliance": 0.0,
                      "size_compliance": 50.0, "product_validity": 50.0}
    assert objective([], user, source)["category_fulfillment_rate"].value == 0


@pytest.mark.parametrize("inspect_product_images", [False, True])
def test_comparison_uses_confirmed_style_blind_evaluator_and_separate_metrics(scripted_catalog, inspect_product_images):
    class RecordingModel(MockModel):
        calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return super().generate(**kwargs)

    profile = EvaluationProfile(
        id="workwear",
        user=UserInput(inspiration_text="Original inspiration", categories={"top": 1, "jacket": 1},
                       budget="120", size="M"),
        style=StyleProfile(taste_profile="Neutral workwear", liked=[
            StyleReference(image_url="", description=text) for text in ["evicted"] + ["reference"] * 20]),
        preferred=["minimalist", "utility"],
        disliked=["loud logo"],
    )
    model = RecordingModel()
    report = run_comparison([profile], scripted_catalog, model, Settings(),
                            inspect_product_images=inspect_product_images)
    case = report["cases"][0]
    assert report["mode"] == "simulated_checkout"
    assert report["inspect_product_images"] is inspect_product_images
    assert case["single_agent"]["metrics"]["recommendation_success_rate"] == 50
    assert case["multi_agent"]["metrics"]["recommendation_success_rate"] == 100
    assert case["multi_agent"]["metrics"]["critic_rejection_rate"] == pytest.approx(200 / 3)
    assert case["multi_agent"]["metrics"]["appeal_success_rate"] == 100
    assert case["multi_agent"]["metrics"]["critic_effectiveness"] == 100
    assert case["multi_agent"]["metrics"]["before_review_size_compliance"] == 100
    assert case["multi_agent"]["metrics"]["after_verification_product_validity"] == 100
    logo_rating = next(rating for rating in case["independent_ratings"] if rating["product_id"] == "mock-logo")
    assert logo_rating["violated_rule"] == "loud logo"
    candidate_calls = [call for call in model.calls if call["task"] in {"baseline_select", "shopper_propose"}]
    assert all(call["context"]["taste_profile"] == "Neutral workwear" and
               not call["images"] and call["context"]["liked_styles"] == [{"description": "reference"}] * 20
               for call in candidate_calls)
    evaluations = [call for call in model.calls if call["task"] == "evaluate_recommendation"]
    assert len(evaluations) == 3
    assert all(set(call["context"]) == {"style", "preferred", "disliked", "product"} for call in evaluations)
    assert all(bool(call["images"]) is inspect_product_images for call in evaluations)
    assert any(call["task"] == "view_product" for call in model.calls) is inspect_product_images
    assert all(bool(item["appearance"]) is inspect_product_images for item in case["multi_agent"]["recommendations"])
    assert case["evaluator_usage"]["model_calls"] == 3
