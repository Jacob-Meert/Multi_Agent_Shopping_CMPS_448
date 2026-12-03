from decimal import Decimal
from math import sqrt

import pytest

from fashion.core.config import Settings
from fashion.demo import MockModel, mock_catalog
from evaluation.baseline import RecommendationRun
from evaluation.evaluate import run_comparison
from evaluation.evaluator import EvaluationProfile, IndependentEvaluator, Rating, objective, quality, request_success
from fashion.core.schemas import CartItem, StyleProfile, StyleReference, UserInput, Verification
from fashion.models.base import ModelSession, ModelUsage
from fashion.providers.carts import SimulatedCartTool


def test_quality_metrics_and_empty_recommendations():
    ratings = [
        Rating(suitable=True, relevance=5, violates_preference=False, justification="Strong match"),
        Rating(suitable=False, relevance=2, violates_preference=True, violated_rule="loud logo",
               justification="Logo conflict"),
    ]
    metrics = {key: metric.value for key, metric in quality(ratings).items()}
    assert metrics == {"suitability_among_recommendations": 50.0, "style_relevance": 3.5,
                       "preference_violation_rate": 50.0}
    assert quality([])["suitability_among_recommendations"].value is None


def test_request_success_counts_empty_slots_and_caps_credit_per_category():
    catalog = mock_catalog()
    tops = [CartItem(product=catalog.products[product_id], size="M") for product_id in ("mock-knit", "mock-linen")]
    rating = Rating(relevance=4, suitable=True, violates_preference=False, justification="Strong match")
    requested = {"top": 1, "jacket": 1}
    assert request_success(requested, tops, [rating, rating]).value == 50
    assert request_success(requested, [], []).value == 0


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
    first_baseline = next(call for call in candidate_calls if call["task"] == "baseline_select")
    first_shopper = next(call for call in candidate_calls if call["task"] == "shopper_propose")
    assert first_baseline["context"]["candidates"] == first_shopper["context"]["candidates"]
    assert all(call["context"]["taste_profile"] == "Neutral workwear" and
               not call["images"] and call["context"]["liked_styles"] == [{"description": "reference"}] * 20
               for call in candidate_calls)
    evaluations = [call for call in model.calls if call["task"] == "evaluate_recommendation"]
    assert len(evaluations) == 3
    assert all(set(call["context"]) == {"style", "preferred", "disliked", "product"} for call in evaluations)
    assert all(bool(call["images"]) is inspect_product_images for call in evaluations)
    assert any(call["task"] == "view_product" for call in model.calls) is inspect_product_images
    assert all(bool(item["appearance"]) is inspect_product_images for item in case["multi_agent"]["recommendations"])
    assert all(bool(item["appearance"]) is inspect_product_images for item in case["single_agent"]["recommendations"])
    for system in ("single_agent", "multi_agent"):
        assert (case[system]["photo_inspection"]["accepted"] > 0) is inspect_product_images
    if not inspect_product_images:
        assert all(not call["images"] for call in model.calls)
    assert case["evaluator_usage"]["model_calls"] == 3


@pytest.mark.parametrize("outcome", ["declined", "failed", "missing"])
def test_both_systems_skip_bad_photos_without_retry_and_respect_cap(scripted_catalog, outcome):
    from fashion.models.base import ModelError
    from fashion.providers.products import CatalogProductSearch

    class BadPhotos(MockModel):
        def _respond(self, task, context):
            if task == "view_product":
                if outcome == "failed":
                    raise ModelError("Image host unavailable")
                return {"promising": False, "reason": "Wrong silhouette", "description": None}
            return super()._respond(task, context)

    if outcome == "missing":
        scripted_catalog = CatalogProductSearch(p.model_copy(update={"image_urls": []})
                                                for p in scripted_catalog.products.values())
    profile = EvaluationProfile(
        id="photos", user=UserInput(inspiration_text="Graphic", categories={"top": 1}, size="M", budget="200"),
        style=StyleProfile(taste_profile="Graphic"), preferred=[], disliked=[],
    )
    report = run_comparison([profile], scripted_catalog, BadPhotos(), Settings(max_proposals_per_trip=2))
    for system in ("single_agent", "multi_agent"):
        run = report["cases"][0][system]
        assert run["attempts"] == 2 and run["stop_reason"] == "attempts_used"
        assert run["recommendations"] == []
        assert run["photo_inspection"][outcome] == 2
        photos = [event for event in run["interactions"] if event["event"].startswith("photo_")]
        assert len({event["product_id"] for event in photos}) == 2
        assert run["usage"]["model_calls"] == (2 if outcome == "missing" else 4)
        if outcome == "failed":
            assert run["metrics"]["token_usage"] is None
            assert run["metrics"]["api_cost"] is None


def test_both_systems_continue_after_photo_decline(scripted_catalog):
    class DeclineLogo(MockModel):
        def _respond(self, task, context):
            if task == "view_product" and "loud logo" in context["listing"].lower():
                return {"promising": False, "reason": "Wrong logo", "description": None}
            return super()._respond(task, context)

    profile = EvaluationProfile(
        id="continue", user=UserInput(inspiration_text="Graphic", categories={"top": 1}, size="M", budget="200"),
        style=StyleProfile(taste_profile="Graphic"), preferred=[], disliked=[],
    )
    case = run_comparison([profile], scripted_catalog, DeclineLogo(), Settings())["cases"][0]
    for system in ("single_agent", "multi_agent"):
        assert case[system]["photo_inspection"]["declined"] == 1
        assert case[system]["photo_inspection"]["accepted"] == 1
        assert case[system]["attempts"] == 2
        assert case[system]["recommendations"][0]["appearance"]


@pytest.mark.parametrize(("mode", "custom", "expected"), [
    ("auto", False, False), ("auto", True, True), ("on", False, True), ("off", True, False),
])
def test_cli_image_mode_applies_to_comparison(tmp_path, monkeypatch, scripted_catalog, mode, custom, expected):
    import json
    from evaluation import evaluate

    output = tmp_path / "report.json"
    argv = ["evaluate", "--image-mode", mode, "--output", str(output)]
    if custom:
        catalog = tmp_path / "catalog.json"
        catalog.write_text(json.dumps([p.model_dump(mode="json") for p in scripted_catalog.products.values()]))
        argv += ["--catalog", str(catalog)]

    def compare(*args, **kwargs):
        assert kwargs["inspect_product_images"] is expected
        return {}

    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr(evaluate, "run_comparison", compare)
    evaluate.main()
    assert json.loads(output.read_text())["requested_image_mode"] == mode


def test_comparison_enforces_same_attempt_cap_and_reuses_queries_and_ratings(scripted_catalog):
    profile = EvaluationProfile(
        id="limited",
        user=UserInput(inspiration_text="Simple workwear", categories={"top": 2}, budget="100", size="M"),
        style=StyleProfile(taste_profile="Neutral workwear"), preferred=["cotton"], disliked=["loud logo"],
    )
    report = run_comparison([profile], scripted_catalog, MockModel(), Settings(max_proposals_per_trip=1),
                            inspect_product_images=False, repeats=3)
    assert report["max_proposals_per_trip"] == 1
    assert report["shared_search"]["limited"]["queries"] == {"top": "Neutral workwear"}
    assert report["shared_search"]["limited"]["usage"]["model_calls"] == 1
    assert sum(case["evaluator_usage"]["model_calls"] for case in report["cases"]) == 1
    for repeat, case in enumerate(report["cases"], start=1):
        assert case["repeat"] == repeat
        assert case["single_agent"]["attempts"] == case["multi_agent"]["attempts"] == 1
        assert case["single_agent"]["stop_reason"] == case["multi_agent"]["stop_reason"] == "attempts_used"
        assert not case["multi_agent"]["recommendations"]
        assert case["multi_agent"]["metrics"]["critic_rejection_rate"] == 100


def test_comparison_uses_same_deterministic_trim_after_repricing(scripted_catalog, monkeypatch):
    class NoModelTrim(MockModel):
        def _respond(self, task, context):
            assert task != "critic_trim"
            return super()._respond(task, context)

    def verify_repriced(self, item):
        return Verification(product=item.product.model_copy(update={"price": Decimal("100")}), can_add=True)

    monkeypatch.setattr(SimulatedCartTool, "verify_item", verify_repriced)
    profile = EvaluationProfile(
        id="repriced",
        user=UserInput(inspiration_text="Graphic streetwear", categories={"top": 1, "jacket": 1}, budget="120", size="M"),
        style=StyleProfile(taste_profile="Graphic streetwear"), preferred=["graphic"], disliked=[],
    )
    case = run_comparison([profile], scripted_catalog, NoModelTrim(), Settings(),
                          inspect_product_images=False)["cases"][0]
    for system in ("single_agent", "multi_agent"):
        assert {item["product"]["id"] for item in case[system]["recommendations"]} == {"mock-logo", "mock-jacket"}
        assert [item["product"]["id"] for item in case[system]["final_cart"]] == ["mock-jacket"]
        assert case[system]["metrics"]["after_verification_budget_compliance"] == 100


def test_comparison_averages_profiles_equally_and_reports_paired_spread(scripted_catalog, monkeypatch):
    def profile(profile_id, count):
        return EvaluationProfile(
            id=profile_id,
            user=UserInput(inspiration_text="Minimalist", categories={"top": count}, budget="120", size="M"),
            style=StyleProfile(taste_profile="Minimalist"), preferred=["cotton", "linen"], disliked=[],
        )

    def result(*product_ids):
        cart = [CartItem(product=scripted_catalog.products[product_id], size="M") for product_id in product_ids]
        return RecommendationRun(cart, cart, 0, ModelUsage(), [], len(cart), "categories_filled")

    baseline_runs = iter([result("mock-knit")] * 4)
    multi_agent_runs = iter([result("mock-knit"), result(), result("mock-knit", "mock-linen"), result("mock-knit")])
    monkeypatch.setattr("evaluation.evaluate.run_baseline", lambda *args, **kwargs: next(baseline_runs))
    monkeypatch.setattr("evaluation.evaluate.run_multi_agent", lambda *args, **kwargs: next(multi_agent_runs))

    report = run_comparison([profile("one-item", 1), profile("three-items", 3)], scripted_catalog, MockModel(),
                            Settings(), inspect_product_images=False, repeats=2)
    assert report["summary"]["single_agent"]["recommendation_success_rate"] == pytest.approx(200 / 3)
    assert report["summary"]["multi_agent"]["recommendation_success_rate"] == pytest.approx(50)
    paired = report["paired_comparison"]
    assert paired["direction"] == "multi_agent_minus_single_agent"
    assert paired["profiles"]["one-item"]["recommendation_success_rate"]["mean"] == -50
    overall = paired["overall"]["recommendation_success_rate"]
    assert overall == pytest.approx({"count": 2, "mean": -50 / 3, "min": -50, "max": 50 / 3,
                                     "stddev": (200 / 3) / sqrt(2)})
