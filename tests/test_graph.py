from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from langgraph.types import Command

from config import Settings
from demo import MockImageSearch, MockModel, build_demo_graph, mock_catalog
from graph import build_graph, session_config
from schemas import StyleProfile, Verification
from tools.cart import SimulatedCartTool
from tools.constraints import cart_total


USER = {"inspiration_text": "Neutral vintage workwear", "categories": {"top": 1, "jacket": 1},
        "budget": "120", "size": "M"}


def prompt(state):
    return state["__interrupt__"][0].value


def submit(graph, config, answer):
    return graph.invoke(Command(resume=answer), config)


def rate_all(state, confirmed=True):
    return {"ratings": [{"image_url": entry["image_url"], "approved": index != 0, "reason": "Test feedback"}
                        for index, entry in enumerate(prompt(state)["images"])], "confirmed": confirmed}


def build_scripted_graph(settings, products):
    carts = SimulatedCartTool(products)
    return build_graph(model=MockModel(), products=products, images=MockImageSearch(),
                       verification=carts, retailer_carts=carts, settings=settings)


def test_interactive_workflow_and_reason_only_appeal(scripted_catalog):
    settings = Settings()
    graph = build_scripted_graph(settings, scripted_catalog)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke(USER, config)
    assert prompt(state)["kind"] == "style_feedback"
    first_urls = {item["image_url"] for item in prompt(state)["images"]}
    state = submit(graph, config, rate_all(state, confirmed=False))
    assert not state["style_confirmed"]
    assert {item["image_url"] for item in prompt(state)["images"]}.isdisjoint(first_urls)
    assert len(state["positive_images"]) == 2
    state = submit(graph, config, rate_all(state))
    assert state["style_confirmed"]
    assert prompt(state)["kind"] == "cart_review"
    assert prompt(state)["reason"] == "categories_filled"
    assert state["rejected_item_ids"] == {"mock-logo"}
    assert state["appealed_item_ids"] == {"mock-jacket"}
    messages = [event for event in state["interactions"] if event.event in {"rejected", "appeal", "appeal_approved"}]
    assert [event.event for event in messages] == ["rejected", "rejected", "appeal", "appeal_approved"]
    assert messages[0].product is None and messages[0].detail
    state = submit(graph, config, {"removed_ids": []})
    assert prompt(state)["kind"] == "decision"
    state = submit(graph, config, {"action": "purchase"})
    assert "__interrupt__" not in state
    assert state["checkout_result"].simulated
    assert set(state["retailer_carts"]) == {"Mock Studio", "Mock Basics"}
    assert len(state["checkout_links"]) == 2


@pytest.mark.parametrize("action", ["redo_style", "shop_again"])
def test_restart_retains_kept_items_and_excludes_removals(action, scripted_catalog):
    settings = Settings()
    graph = build_scripted_graph(settings, scripted_catalog)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke({**USER, "confirmed_style": StyleProfile(taste_profile="Neutral vintage workwear")}, config)
    removed = next(item for item in state["cart"] if item.product.id == "mock-knit")
    state = submit(graph, config, {"removed_ids": [removed.product.id]})
    assert prompt(state)["kind"] == "decision"
    assert [item.product.id for item in state["cart"]] == ["mock-jacket"]
    assert removed.product.image_urls == state["negative_images"]
    assert "Removed Ribbed knit" in state["taste_profile"]
    state = submit(graph, config, {"action": action})
    if action == "redo_style":
        assert prompt(state)["kind"] == "style_feedback"
        assert not state["style_confirmed"]
        assert [item.product.id for item in state["cart"]] == ["mock-jacket"]
        state = submit(graph, config, rate_all(state))
    assert [item.product.id for item in state["cart"]] == ["mock-jacket", "mock-linen"]
    proposed_ids = [event.product_id for event in state["interactions"] if event.event == "proposal"]
    assert len(set(proposed_ids)) == len(proposed_ids)


def test_invalid_input_to_an_interrupt_can_be_corrected():
    settings = Settings()
    graph = build_demo_graph(settings)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke(USER, config)
    state = submit(graph, config, {"ratings": [], "confirmed": True})
    assert prompt(state)["kind"] == "style_feedback"
    assert "Approve or deny each" in prompt(state)["error"]
    state = submit(graph, config, rate_all(state))
    assert prompt(state)["kind"] == "cart_review"


def test_cutoff_extension_renews_search_and_decline_reaches_review(scripted_catalog):
    settings = Settings(max_proposals_per_window=1)
    graph = build_scripted_graph(settings, scripted_catalog)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke({**USER, "confirmed_style": StyleProfile(taste_profile="Neutral workwear")}, config)
    assert prompt(state)["kind"] == "extend"
    assert prompt(state)["reason"] == "proposal_limit"
    assert state["rejected_item_ids"] == {"mock-logo"}
    state = submit(graph, config, {"extend": True})
    assert prompt(state)["kind"] == "extend"
    assert len(state["cart"]) == 1
    state = submit(graph, config, {"extend": False})
    assert prompt(state)["kind"] == "cart_review"
    assert len(state["cart"]) == 1


@pytest.mark.parametrize("reason", ["time_cutoff", "token_cutoff"])
def test_configured_resource_cutoff_routes_to_extension(reason, monkeypatch):
    class MeteredModel(MockModel):
        def generate(self, **kwargs):
            return replace(super().generate(**kwargs), input_tokens=3, output_tokens=2)

    if reason == "time_cutoff":
        ticks = iter([0.0, 0.0, 2.0])
        monkeypatch.setattr("graph.monotonic", lambda: next(ticks))
        settings = Settings(shopping_time_seconds=1)
    else:
        settings = Settings(shopping_token_limit=5)
    source = mock_catalog()
    carts = SimulatedCartTool(source)
    graph = build_graph(model=MeteredModel(), products=source, images=MockImageSearch(),
                        verification=carts, retailer_carts=carts, settings=settings)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke({**USER, "confirmed_style": StyleProfile(taste_profile="Neutral workwear")}, config)
    assert prompt(state)["kind"] == "extend"
    assert prompt(state)["reason"] == reason
    assert prompt(state)["tokens_used"] >= 5


@pytest.mark.parametrize(("budget", "size", "category", "reason"), [
    ("10", "M", "jacket", "budget_full"),
    ("100", "XXS", "dress", "catalog_exhausted"),
])
def test_search_exhaustion_and_budget_exhaustion(budget, size, category, reason):
    settings = Settings()
    graph = build_demo_graph(settings)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke({**USER, "budget": budget, "size": size, "categories": {category: 1},
                          "confirmed_style": StyleProfile(taste_profile="Vintage")}, config)
    assert not state["cart"]
    assert prompt(state)["kind"] == "cart_review"
    assert prompt(state)["reason"] == reason


def test_both_agents_receive_the_same_style_and_failed_appeal_is_final():
    class RecordingModel(MockModel):
        calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            response = super().generate(**kwargs)
            if kwargs["task"] == "critic_appeal":
                return replace(response, data={"approved": False, "reason": "The fit is still excessive."})
            return response

    settings = Settings()
    source = mock_catalog()
    carts = SimulatedCartTool(source)
    model = RecordingModel()
    graph = build_graph(model=model, products=source, images=MockImageSearch(), verification=carts, retailer_carts=carts)
    config = session_config(settings, uuid4().hex)
    style = StyleProfile(taste_profile="Olive vintage workwear", positive_images=["liked"], negative_images=["disliked"])
    state = graph.invoke({**USER, "categories": {"jacket": 2}, "confirmed_style": style}, config)
    assert state["rejected_item_ids"] == {"mock-jacket"}
    assert state["appealed_item_ids"] == {"mock-jacket"}
    assert prompt(state)["kind"] == "cart_review"
    shopper = next(call for call in model.calls if call["task"] == "shopper_propose")
    critic = next(call for call in model.calls if call["task"] == "critic_judge")
    assert shopper["images"][:2] == critic["images"][:2]
    assert shopper["context"]["taste_profile"] == critic["context"]["taste_profile"]
    assert shopper["instructions"] != critic["instructions"]
    assert next(call for call in model.calls if call["task"] == "shopper_appeal")["context"]["rejection_reason"]
    assert [event.event for event in state["interactions"]].count("appeal") == 1
    assert [event.event for event in state["interactions"]].count("appeal_rejected") == 1


def test_purchaser_drops_unavailable_and_trim_always_progresses(scripted_catalog):
    class Repriced(SimulatedCartTool):
        def verify_item(self, item):
            if item.product.category == "jacket":
                return Verification(can_add=False)
            return Verification(product=item.product.model_copy(update={"price": Decimal("110")}), can_add=True)

    class UnhelpfulTrimModel(MockModel):
        def _respond(self, task, context):
            if task == "critic_trim":
                return {"remove_ids": ["unrecognized-product"]}
            return super()._respond(task, context)

    settings = Settings()
    carts = Repriced(scripted_catalog)
    graph = build_graph(model=UnhelpfulTrimModel(), products=scripted_catalog, images=MockImageSearch(),
                        verification=carts, retailer_carts=carts)
    config = session_config(settings, uuid4().hex)
    state = graph.invoke({**USER, "budget": "150", "categories": {"top": 1, "pants": 1, "jacket": 1},
                          "confirmed_style": StyleProfile(taste_profile="Vintage workwear")}, config)
    assert len(state["cart"]) == 3
    state = submit(graph, config, {"removed_ids": []})
    state = submit(graph, config, {"action": "purchase"})
    assert len(state["cart"]) == 1
    assert state["cart"][0].product.category != "jacket"
    assert cart_total(state["cart"]) == Decimal("110")
    assert any(event.event == "budget_trim" for event in state["interactions"])
    assert len(state["retailer_carts"]) == 1
