import argparse
import json
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from statistics import mean, stdev
from time import monotonic
from types import SimpleNamespace

from pydantic import TypeAdapter

from fashion.agents import shopper
from fashion.agents.base import Agents
from fashion.models.claude import MODEL, ClaudeModel
from fashion.core.config import LIKED_LIMIT, Settings
from fashion.demo import MockModel, mock_catalog
from evaluation.baseline import RecommendationRun, run_baseline
from evaluation.evaluator import EvaluationProfile, IndependentEvaluator, Measurement, Rating
from evaluation.evaluator import collaboration, objective, performance, quality, request_success
from fashion.pipeline.graph import initial_state
from fashion.models.base import ModelSession, MultimodalModel
from fashion.pipeline.nodes import with_model
from fashion.pipeline.shopping import build_shopping_graph
from fashion.providers.carts import SimulatedCartTool
from fashion.core.rules import append_fifo
from fashion.pipeline.purchase import run_purchase
from fashion.providers.products import CatalogProductSearch, ProductSearchTool


DIRECTORY = Path(__file__).resolve().parent
SYSTEMS = ("single_agent", "multi_agent")


def run_multi_agent(
    profile: EvaluationProfile, products: ProductSearchTool, model: MultimodalModel, settings: Settings,
    *, inspect_product_images: bool = True, search_keywords: Mapping[str, str] | None = None,
) -> RecommendationRun:
    # The Curator's conversation is out of scope here, so shopping and the purchase tool run without it.
    simulated = SimulatedCartTool(products)
    agents = Agents(shopper=SimpleNamespace(
        propose=partial(shopper.propose, search_keywords=search_keywords),
        consider_appeal=shopper.consider_appeal,
    ))
    shopping = build_shopping_graph(model=model, shopper=agents.shopper, critic=agents.critic,
                                    products=products, retailer_carts=simulated, settings=settings,
                                    inspect_product_images=inspect_product_images)

    def buy(state, session):
        return run_purchase(state, session, critic=agents.critic, verification=simulated, retailer_carts=simulated,
                            deterministic_trim=True)

    config = {"recursion_limit": settings.recursion_limit}
    started = monotonic()
    shopped = shopping.invoke(initial_state(profile.user, profile.style), config)
    final = {**shopped, **with_model(model, settings, buy)(shopped)}
    if not final["checkout_result"].simulated:
        raise RuntimeError("The evaluation must use simulated checkout.")
    return RecommendationRun(shopped["cart"], final["cart"], monotonic() - started,
                             final["usage"], final["interactions"], shopped["proposed_count"], shopped["stop_reason"])


def _shared_queries(profile: EvaluationProfile, session: ModelSession) -> dict[str, str]:
    constraints = profile.user.constraints()
    queries = {}
    for category, count in constraints.categories.items():
        category_constraints = constraints.model_copy(update={"categories": {category: count}})
        context = shopper.shopping_context(profile.style, category_constraints, [])
        context.update(request=profile.user.request or profile.user.inspiration_text, last_rejection_reason=None)
        search = session.ask("shopper_query", shopper.QUERY_PROMPT, context, [], shopper.SearchQuery)
        queries[category] = search.query if search.category.lower() == category else category
    return queries


def _values(metrics: dict[str, Measurement]) -> dict[str, float | None]:
    values = {name: metric.value for name, metric in metrics.items()}
    approved = values.get("critic_approved_suitability")
    rejected = values.get("critic_rejected_suitability")
    if "critic_approved_suitability" in metrics:
        values["critic_effectiveness"] = None if approved is None or rejected is None else approved - rejected
    return values


def _mean_metrics(rows: list[dict[str, float | None]]) -> dict[str, float | None]:
    averages = {}
    for name in rows[0]:
        values = [value for row in rows if (value := row[name]) is not None]
        incomplete_usage = name in {"token_usage", "api_cost"} and len(values) != len(rows)
        averages[name] = mean(values) if values and not incomplete_usage else None
    return averages


def _paired_differences(case: dict) -> dict[str, float | None]:
    baseline = case["single_agent"]["metrics"]
    multi_agent = case["multi_agent"]["metrics"]
    return {
        name: None if value is None or multi_agent[name] is None else multi_agent[name] - value
        for name, value in baseline.items()
    }


def _spread(rows: list[dict[str, float | None]]) -> dict:
    summary = {}
    for name in rows[0]:
        values = [value for row in rows if (value := row[name]) is not None]
        summary[name] = {
            "count": len(values),
            "mean": mean(values) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
            "stddev": stdev(values) if len(values) > 1 else None,
        }
    return summary


def _measure(run: RecommendationRun, profile: EvaluationProfile, source: ProductSearchTool,
             evaluator: IndependentEvaluator) -> tuple[dict[str, Measurement], list[dict]]:
    ratings = [evaluator.assess(item.product) for item in run.recommendations]
    metrics = {**quality(ratings), **performance(run)}
    metrics["recommendation_success_rate"] = request_success(profile.user.categories, run.recommendations, ratings)
    for stage, cart in (("before_review", run.recommendations), ("after_verification", run.final_cart)):
        metrics.update({f"{stage}_{key}": value for key, value in objective(cart, profile.user, source).items()})
    return metrics, [
        {"product_id": item.product.id, **rating.model_dump(mode="json")}
        for item, rating in zip(run.recommendations, ratings)
    ]


def _score_case(runs: dict[str, RecommendationRun], profile: EvaluationProfile, products: ProductSearchTool,
                judge: IndependentEvaluator, label: str, progress: Callable[[str], None] | None) -> dict:
    # Present distinct products without labelling their system or decision.
    products_to_judge = {
        product.model_dump_json(): product
        for run in runs.values()
        for product in [*(item.product for item in run.recommendations),
                        *(event.product for event in run.interactions if event.product is not None)]
    }
    if progress:
        uncached = len(products_to_judge.keys() - judge.cache.keys())
        progress(f"{label} - scoring {uncached} new products")
    independent_ratings = [
        {"product_id": product.id, **judge.assess(product).model_dump(mode="json")}
        for _, product in sorted(products_to_judge.items())
    ]
    case = {"independent_ratings": independent_ratings, "evaluator_usage": judge.session.usage.model_dump(mode="json")}
    for system, run in runs.items():
        metrics, ratings = _measure(run, profile, products, judge)
        if system == "multi_agent":
            metrics.update(collaboration(run.interactions, judge))
        case[system] = {
            "metrics": _values(metrics),
            "counts": {key: {"numerator": value.numerator, "denominator": value.denominator}
                       for key, value in metrics.items()},
            "recommendations": [item.model_dump(mode="json") for item in run.recommendations],
            "final_cart": [item.model_dump(mode="json") for item in run.final_cart],
            "ratings": ratings,
            "usage": run.usage.model_dump(mode="json"),
            "interactions": [item.model_dump(mode="json") for item in run.interactions],
            "attempts": run.attempts,
            "stop_reason": run.stop_reason,
            "photo_inspection": {
                outcome: sum(event.event == "photo_" + outcome for event in run.interactions)
                for outcome in ("accepted", "declined", "failed", "missing")
            },
        }
    return case


def run_comparison(
    profiles: list[EvaluationProfile],
    products: ProductSearchTool,
    model: MultimodalModel,
    settings: Settings,
    evaluator_model: MultimodalModel | None = None,
    *,
    inspect_product_images: bool = True,
    repeats: int = 1,
    progress: Callable[[str], None] | None = None,
) -> dict:
    if not profiles or len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("Evaluation requires profiles with unique IDs.")
    if repeats < 1:
        raise ValueError("Evaluation requires at least one repeat.")
    cases = []
    profile_means = {system: [] for system in SYSTEMS}
    shared_search = {}
    profile_differences = {}
    differences_by_repeat: list[list[dict[str, float | None]]] = [[] for _ in range(repeats)]
    for index, profile in enumerate(profiles, start=1):
        label = f"[{index}/{len(profiles)}] {profile.id}"
        style = profile.style.model_copy(update={
            "liked": append_fifo([], profile.style.liked, LIKED_LIMIT),
        })
        profile = profile.model_copy(update={"style": style})
        if progress:
            progress(f"{label} - preparing shared search queries")
        search_session = ModelSession(model, settings)
        started = monotonic()
        queries = _shared_queries(profile, search_session)
        shared_search[profile.id] = {
            "queries": queries,
            "execution_seconds": monotonic() - started,
            "usage": search_session.usage.model_dump(mode="json"),
        }
        rating_cache: dict[str, Rating] = {}
        profile_cases = []
        for repeat in range(1, repeats + 1):
            turn = f"{label} run {repeat}/{repeats}"
            if progress:
                progress(f"{turn} - running single-agent baseline")
            baseline = run_baseline(profile.user, profile.style, products, model, settings, search_keywords=queries,
                                    inspect_product_images=inspect_product_images)
            if progress:
                progress(f"{turn} - running multi-agent workflow")
            multi_agent = run_multi_agent(profile, products, model, settings,
                                          inspect_product_images=inspect_product_images, search_keywords=queries)
            runs = {"single_agent": baseline, "multi_agent": multi_agent}
            session = ModelSession(evaluator_model or model, settings)
            judge = IndependentEvaluator(session, profile, inspect_product_images=inspect_product_images,
                                         cache=rating_cache)
            profile_cases.append({
                "profile_id": profile.id,
                "repeat": repeat,
                **_score_case(runs, profile, products, judge, turn, progress),
            })
            if progress:
                progress(f"{turn} - complete")
        cases.extend(profile_cases)
        for system in SYSTEMS:
            profile_means[system].append(_mean_metrics([case[system]["metrics"] for case in profile_cases]))
        differences = [_paired_differences(case) for case in profile_cases]
        profile_differences[profile.id] = _spread(differences)
        for repeat, values in enumerate(differences):
            differences_by_repeat[repeat].append(values)
    return {
        "mode": "simulated_checkout",
        "inspect_product_images": inspect_product_images,
        "image_mode": "on" if inspect_product_images else "off",
        "repeats": repeats,
        "max_proposals_per_trip": settings.max_proposals_per_trip,
        "shared_search": shared_search,
        "summary": {system: _mean_metrics(rows) for system, rows in profile_means.items()},
        "paired_comparison": {
            "direction": "multi_agent_minus_single_agent",
            "profiles": profile_differences,
            "overall": _spread([_mean_metrics(rows) for rows in differences_by_repeat]),
        },
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare shopping workflows using simulated checkout.")
    parser.add_argument("--profiles", type=Path, default=DIRECTORY / "profiles.json")
    parser.add_argument("--profile", help="Run just one profile by its ID.")
    parser.add_argument("--repeats", type=int, default=1, help="Number of paired runs per profile.")
    parser.add_argument("--catalog", type=Path, help="Optional fixed JSON array of Product records.")
    parser.add_argument("--image-mode", choices=("auto", "on", "off"), default="auto",
                        help="Product photos for both systems and judge. Auto: on for --catalog, off for built-in swatches.")
    parser.add_argument("--output", type=Path, default=DIRECTORY / "results" / "comparison.json")
    parser.add_argument("--model", choices=("mock", "claude"), default="mock", help="claude makes paid API calls.")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be at least 1")

    profiles = TypeAdapter(list[EvaluationProfile]).validate_json(args.profiles.read_text(encoding="utf-8"))
    if args.profile:
        profiles = [profile for profile in profiles if profile.id == args.profile]
        if not profiles:
            parser.error(f"profile {args.profile!r} was not found in {args.profiles}")
    catalog = CatalogProductSearch.from_json(args.catalog) if args.catalog else mock_catalog()
    settings = Settings.from_env()
    model = ClaudeModel() if args.model == "claude" else MockModel()
    inspect_images = args.image_mode == "on" or (args.image_mode == "auto" and args.catalog is not None)
    report = run_comparison(profiles, catalog, model, settings, inspect_product_images=inspect_images,
                            repeats=args.repeats,
                            progress=lambda message: print(message, flush=True))
    report["catalog"] = str(args.catalog) if args.catalog else "synthetic demo fixture"
    report["model"] = MODEL if args.model == "claude" else "scripted mock"
    report["requested_image_mode"] = args.image_mode
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Compared {len(profiles)} profiles with {args.repeats} paired runs each and wrote {args.output}")


if __name__ == "__main__":
    main()
