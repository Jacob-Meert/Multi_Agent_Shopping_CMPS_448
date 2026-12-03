import argparse
import json
from collections.abc import Callable
from pathlib import Path
from time import monotonic

from pydantic import TypeAdapter

from fashion.agents.base import Agents
from fashion.models.claude import MODEL, ClaudeModel
from fashion.core.config import LIKED_LIMIT, Settings
from fashion.demo import MockModel, mock_catalog
from evaluation.baseline import RecommendationRun, run_baseline
from evaluation.evaluator import EvaluationProfile, IndependentEvaluator, Measurement
from evaluation.evaluator import collaboration, objective, performance, quality
from fashion.pipeline.graph import initial_state
from fashion.models.base import ModelSession, MultimodalModel
from fashion.pipeline.nodes import with_model
from fashion.pipeline.shopping import build_shopping_graph
from fashion.providers.carts import SimulatedCartTool
from fashion.core.rules import append_fifo
from fashion.pipeline.purchase import run_purchase
from fashion.providers.products import CatalogProductSearch, ProductSearchTool


DIRECTORY = Path(__file__).resolve().parent


def run_multi_agent(
    profile: EvaluationProfile, products: ProductSearchTool, model: MultimodalModel, settings: Settings,
    *, inspect_product_images: bool = True,
) -> RecommendationRun:
    # The Curator's conversation is out of scope here, so shopping and the purchase tool run without it.
    simulated = SimulatedCartTool(products)
    agents = Agents()
    shopping = build_shopping_graph(model=model, shopper=agents.shopper, critic=agents.critic,
                                    products=products, retailer_carts=simulated, settings=settings,
                                    inspect_product_images=inspect_product_images)

    def buy(state, session):
        return run_purchase(state, session, critic=agents.critic, verification=simulated, retailer_carts=simulated)

    config = {"recursion_limit": settings.recursion_limit}
    started = monotonic()
    shopped = shopping.invoke(initial_state(profile.user, profile.style), config)
    final = {**shopped, **with_model(model, settings, buy)(shopped)}
    if not final["checkout_result"].simulated:
        raise RuntimeError("The evaluation must use simulated checkout.")
    return RecommendationRun(shopped["cart"], final["cart"], monotonic() - started,
                             final["usage"], final["interactions"])


def _values(metrics: dict[str, Measurement]) -> dict[str, float | None]:
    values = {name: metric.value for name, metric in metrics.items()}
    approved = values.get("critic_approved_suitability")
    rejected = values.get("critic_rejected_suitability")
    if "critic_approved_suitability" in metrics:
        values["critic_effectiveness"] = None if approved is None or rejected is None else approved - rejected
    return values


def _aggregate(rows: list[dict[str, Measurement]]) -> dict[str, float | None]:
    metrics = {}
    for name, first in rows[0].items():
        # An average token total or cost across runs requires complete usage for all runs.
        if name in {"token_usage", "api_cost"} and any(not row[name].denominator for row in rows):
            metrics[name] = Measurement(0, 0, first.scale)
            continue
        metrics[name] = Measurement(sum(row[name].numerator for row in rows),
                                    sum(row[name].denominator for row in rows), first.scale)
    return _values(metrics)


def _measure(run: RecommendationRun, profile: EvaluationProfile, source: ProductSearchTool,
             evaluator: IndependentEvaluator) -> tuple[dict[str, Measurement], list[dict]]:
    ratings = [evaluator.assess(item.product) for item in run.recommendations]
    metrics = {**quality(ratings), **performance(run)}
    for stage, cart in (("before_review", run.recommendations), ("after_verification", run.final_cart)):
        metrics.update({f"{stage}_{key}": value for key, value in objective(cart, profile.user, source).items()})
    return metrics, [
        {"product_id": item.product.id, **rating.model_dump(mode="json")}
        for item, rating in zip(run.recommendations, ratings)
    ]


def run_comparison(
    profiles: list[EvaluationProfile],
    products: ProductSearchTool,
    model: MultimodalModel,
    settings: Settings,
    evaluator_model: MultimodalModel | None = None,
    *,
    inspect_product_images: bool = True,
    progress: Callable[[str], None] | None = None,
) -> dict:
    if not profiles or len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("Evaluation requires profiles with unique IDs.")
    cases = []
    measurements: dict[str, list[dict[str, Measurement]]] = {"single_agent": [], "multi_agent": []}
    for index, profile in enumerate(profiles, start=1):
        label = f"[{index}/{len(profiles)}] {profile.id}"
        style = profile.style.model_copy(update={
            "liked": append_fifo([], profile.style.liked, LIKED_LIMIT),
        })
        profile = profile.model_copy(update={"style": style})
        if progress:
            progress(f"{label} - running single-agent baseline")
        baseline = run_baseline(profile.user, profile.style, products, model, settings)
        if progress:
            progress(f"{label} - running multi-agent workflow")
        multi_agent = run_multi_agent(profile, products, model, settings,
                                      inspect_product_images=inspect_product_images)
        runs = {"single_agent": baseline, "multi_agent": multi_agent}
        session = ModelSession(evaluator_model or model, settings)
        judge = IndependentEvaluator(session, profile, inspect_product_images=inspect_product_images)
        # Present individual products in a stable order without labelling their system or decision.
        products_to_judge = {
            product.model_dump_json(): product
            for run in runs.values()
            for product in [*(item.product for item in run.recommendations),
                            *(event.product for event in run.interactions if event.product is not None)]
        }
        if progress:
            progress(f"{label} - scoring {len(products_to_judge)} distinct products")
        for key in sorted(products_to_judge):
            judge.assess(products_to_judge[key])
        case = {"profile_id": profile.id}
        for system, run in runs.items():
            metrics, ratings = _measure(run, profile, products, judge)
            if system == "multi_agent":
                metrics.update(collaboration(run.interactions, judge))
            measurements[system].append(metrics)
            case[system] = {
                "metrics": _values(metrics),
                "counts": {key: {"numerator": value.numerator, "denominator": value.denominator}
                           for key, value in metrics.items()},
                "recommendations": [item.model_dump(mode="json") for item in run.recommendations],
                "final_cart": [item.model_dump(mode="json") for item in run.final_cart],
                "ratings": ratings,
                "usage": run.usage.model_dump(mode="json"),
                "interactions": [item.model_dump(mode="json") for item in run.interactions],
            }
        case["independent_ratings"] = [
            {"product_id": products_to_judge[key].id, **rating.model_dump(mode="json")}
            for key, rating in judge.cache.items()
        ]
        case["evaluator_usage"] = session.usage.model_dump(mode="json")
        cases.append(case)
        if progress:
            progress(f"{label} - complete")
    return {
        "mode": "simulated_checkout",
        "inspect_product_images": inspect_product_images,
        "summary": {system: _aggregate(rows) for system, rows in measurements.items()},
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare shopping workflows using simulated checkout.")
    parser.add_argument("--profiles", type=Path, default=DIRECTORY / "profiles.json")
    parser.add_argument("--profile", help="Run just one profile by its ID.")
    parser.add_argument("--catalog", type=Path, help="Optional fixed JSON array of Product records.")
    parser.add_argument("--output", type=Path, default=DIRECTORY / "results" / "comparison.json")
    parser.add_argument("--model", choices=("mock", "claude"), default="mock", help="claude makes paid API calls.")
    args = parser.parse_args()

    profiles = TypeAdapter(list[EvaluationProfile]).validate_json(args.profiles.read_text(encoding="utf-8"))
    if args.profile:
        profiles = [profile for profile in profiles if profile.id == args.profile]
        if not profiles:
            parser.error(f"profile {args.profile!r} was not found in {args.profiles}")
    catalog = CatalogProductSearch.from_json(args.catalog) if args.catalog else mock_catalog()
    settings = Settings.from_env()
    model = ClaudeModel() if args.model == "claude" else MockModel()
    report = run_comparison(profiles, catalog, model, settings, inspect_product_images=args.catalog is not None,
                            progress=lambda message: print(message, flush=True))
    report["catalog"] = str(args.catalog) if args.catalog else "synthetic demo fixture"
    report["model"] = MODEL if args.model == "claude" else "scripted mock"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Compared {len(profiles)} profiles and wrote {args.output}")


if __name__ == "__main__":
    main()
