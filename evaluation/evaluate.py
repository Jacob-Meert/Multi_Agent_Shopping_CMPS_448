import argparse
import json
from pathlib import Path
from time import monotonic

from langgraph.types import Command
from pydantic import TypeAdapter

from config import NEGATIVE_IMAGE_LIMIT, POSITIVE_IMAGE_LIMIT, Settings
from demo import MockImageSearch, MockModel, mock_catalog
from evaluation.baseline import RecommendationRun, run_baseline
from evaluation.evaluator import EvaluationProfile, IndependentEvaluator, Measurement
from evaluation.evaluator import collaboration, objective, performance, quality
from graph import build_graph, session_config
from llm import ModelSession, MultimodalModel
from tools.cart import SimulatedCartTool
from tools.constraints import append_fifo
from tools.product_search import CatalogProductSearch, ProductSearchTool


DIRECTORY = Path(__file__).resolve().parent


def run_multi_agent(
    profile: EvaluationProfile, products: ProductSearchTool, model: MultimodalModel, settings: Settings
) -> RecommendationRun:
    simulated = SimulatedCartTool(products)
    graph = build_graph(model=model, products=products, images=MockImageSearch(),
                        verification=simulated, retailer_carts=simulated, settings=settings)
    config = session_config(settings, profile.id)
    started = monotonic()
    state = graph.invoke({**profile.user.model_dump(), "confirmed_style": profile.style}, config)
    if state["__interrupt__"][0].value["kind"] == "extend":
        state = graph.invoke(Command(resume={"extend": False}), config)
    if state["__interrupt__"][0].value["kind"] != "cart_review":
        raise RuntimeError("The evaluation graph should stop at cart review.")
    recommendations = state["cart"]
    state = graph.invoke(Command(resume={"removed_ids": []}), config)
    if state["__interrupt__"][0].value["kind"] != "decision":
        raise RuntimeError("The evaluation graph should ask for the next action after review.")
    config = session_config(settings, profile.id, len(recommendations))
    state = graph.invoke(Command(resume={"action": "purchase"}), config)
    if state.get("__interrupt__") or not state["checkout_result"].simulated:
        raise RuntimeError("The evaluation graph must complete with simulated checkout.")
    return RecommendationRun(recommendations, state["cart"], monotonic() - started,
                             state["usage"], state["interactions"])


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
) -> dict:
    if not profiles or len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("Evaluation requires profiles with unique IDs.")
    cases = []
    measurements: dict[str, list[dict[str, Measurement]]] = {"single_agent": [], "multi_agent": []}
    for profile in profiles:
        style = profile.style.model_copy(update={
            "positive_images": append_fifo([], profile.style.positive_images, POSITIVE_IMAGE_LIMIT),
            "negative_images": append_fifo([], profile.style.negative_images, NEGATIVE_IMAGE_LIMIT),
        })
        profile = profile.model_copy(update={"style": style})
        runs = {
            "single_agent": run_baseline(profile.user, profile.style, products, model, settings),
            "multi_agent": run_multi_agent(profile, products, model, settings),
        }
        session = ModelSession(evaluator_model or model, settings)
        judge = IndependentEvaluator(session, profile)
        # Present individual products in a stable order without labelling their system or decision.
        products_to_judge = {
            product.model_dump_json(): product
            for run in runs.values()
            for product in [*(item.product for item in run.recommendations),
                            *(event.product for event in run.interactions if event.product is not None)]
        }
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
    return {
        "mode": "simulated_checkout",
        "summary": {system: _aggregate(rows) for system, rows in measurements.items()},
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare shopping workflows using simulated checkout.")
    parser.add_argument("--profiles", type=Path, default=DIRECTORY / "profiles.json")
    parser.add_argument("--catalog", type=Path, help="Optional fixed JSON array of Product records.")
    parser.add_argument("--output", type=Path, default=DIRECTORY / "results" / "comparison.json")
    args = parser.parse_args()

    profiles = TypeAdapter(list[EvaluationProfile]).validate_json(args.profiles.read_text(encoding="utf-8"))
    catalog = CatalogProductSearch.from_json(args.catalog) if args.catalog else mock_catalog()
    report = run_comparison(profiles, catalog, MockModel(), Settings.from_env())
    report["catalog"] = str(args.catalog) if args.catalog else "synthetic demo fixture"
    report["model"] = "scripted mock"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Compared {len(profiles)} profiles and wrote {args.output}")


if __name__ == "__main__":
    main()
