from decimal import Decimal

import pytest

from fashion.core.config import Settings
from fashion.demo import MockModel, mock_catalog
from evaluation.evaluate import run_comparison
from evaluation.evaluator import EvaluationProfile, Rating, objective, quality
from fashion.core.schemas import CartItem, StyleProfile, StyleReference, UserInput


def test_quality_metrics_and_empty_recommendations():
    ratings = [
        Rating(suitable=True, relevance=5, violates_preference=False, justification="Strong match"),
        Rating(suitable=False, relevance=2, violates_preference=True, justification="Logo conflict"),
    ]
    metrics = {key: metric.value for key, metric in quality(ratings).items()}
    assert metrics == {"recommendation_success_rate": 50.0, "style_relevance": 3.5,
                       "preference_violation_rate": 50.0}
    assert quality([])["recommendation_success_rate"].value is None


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


def test_comparison_uses_confirmed_style_blind_evaluator_and_separate_metrics(scripted_catalog):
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
    report = run_comparison([profile], scripted_catalog, model, Settings())
    case = report["cases"][0]
    assert report["mode"] == "simulated_checkout"
    assert case["single_agent"]["metrics"]["recommendation_success_rate"] == 50
    assert case["multi_agent"]["metrics"]["recommendation_success_rate"] == 100
    assert case["multi_agent"]["metrics"]["critic_rejection_rate"] == pytest.approx(200 / 3)
    assert case["multi_agent"]["metrics"]["appeal_success_rate"] == 100
    assert case["multi_agent"]["metrics"]["critic_effectiveness"] == 100
    assert case["multi_agent"]["metrics"]["before_review_size_compliance"] == 100
    assert case["multi_agent"]["metrics"]["after_verification_product_validity"] == 100
    candidate_calls = [call for call in model.calls if call["task"] in {"baseline_select", "shopper_propose"}]
    assert all(call["context"]["taste_profile"] == "Neutral workwear" and
               not call["images"] and call["context"]["liked_styles"] == [{"description": "reference"}] * 20
               for call in candidate_calls)
    evaluations = [call for call in model.calls if call["task"] == "evaluate_recommendation"]
    assert len(evaluations) == 3
    assert all(set(call["context"]) == {"style", "preferred", "disliked", "product"} for call in evaluations)
    assert case["evaluator_usage"]["model_calls"] == 3
