from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.types import Command

from fashion.agents import critic, shopper
from fashion.agents.base import Agents
from fashion.agents.shopper import ShopperTurn
from fashion.core.config import Settings
from fashion.demo import MockImageSearch, MockModel, mock_catalog
from fashion.pipeline.graph import build_graph, session_config
from fashion.models.base import ModelError
from fashion.core.schemas import CriticDecision, CuratorTurn, Proposal, StyleProfile, StyleReference, Verification
from fashion.providers.carts import CartToolError, SimulatedCartTool
from fashion.core.rules import cart_total


USER = {"inspiration_text": "Neutral vintage workwear", "categories": {"top": 1, "jacket": 1},
        "budget": "120", "size": "M"}
STYLE = StyleProfile(taste_profile="Neutral vintage workwear")


class Chat:
    """Drives one session the way a UI does."""

    def __init__(self, products=None, *, model=None, carts=None, agents=Agents(), settings=None, user=USER, style=STYLE):
        products = products or mock_catalog()
        settings = settings or Settings()
        carts = carts or SimulatedCartTool(products)
        self.graph = build_graph(model=model or MockModel(), products=products, images=MockImageSearch(),
                                 verification=carts, retailer_carts=carts, agents=agents, settings=settings)
        self.config = session_config(settings, uuid4().hex)
        self.state = self.graph.invoke({**user, "confirmed_style": style} if style else user, self.config)

    def say(self, text="", **attachments):
        self.state = self.graph.invoke(Command(resume={"text": text, **attachments}), self.config)
        return self.state

    @property
    def prompt(self):
        return self.state["__interrupt__"][0].value

    @property
    def cart_ids(self):
        return [item.product.id for item in self.state["cart"]]

    def events(self, *names):
        return [event for event in self.state["interactions"] if event.event in names]


def test_full_conversation_loops_back_to_the_curator(scripted_catalog):
    chat = Chat(scripted_catalog, style=None)
    assert chat.prompt["kind"] == "chat"
    shown = chat.prompt["images"]
    chat.say(ratings=[{"image_url": image["image_url"], "approved": index != 0, "reason": "Test"}
                      for index, image in enumerate(shown)])
    assert len(chat.state["liked"]) == 5 and len(chat.state["disliked"]) == 1
    assert chat.state["liked"][0].reason == "Test" and chat.state["liked"][0].description
    assert "Approved reference" in chat.state["taste_profile"]
    chat.say("Show me more references")
    assert {image["image_url"] for image in chat.prompt["images"]}.isdisjoint(image["image_url"] for image in shown)
    chat.say("I prefer zzz")
    assert "zzz" in chat.state["taste_profile"]

    chat.say("Go shopping")
    assert chat.prompt["kind"] == "chat"
    assert chat.prompt["stop_reason"] == "categories_filled"
    assert "Your cart has" in chat.prompt["messages"][-1]["text"]
    assert [event.event for event in chat.events("rejected", "appeal", "appeal_approved")] == [
        "rejected", "rejected", "appeal", "appeal_approved"]

    chat.say("Purchase my cart")
    assert len(chat.prompt["checkout"]["checkout_links"]) == 2
    chat.say("Now go shopping for 1 pants with a budget of 300")
    assert len(chat.cart_ids) == 3
    assert chat.prompt["checkout"] is None
    chat.say("I'm done")
    assert "__interrupt__" not in chat.state


def test_removals_update_style_and_are_refilled_only_when_shopping_again(scripted_catalog):
    chat = Chat(scripted_catalog)
    chat.say("Go shopping")
    removed = next(item for item in chat.state["cart"] if item.product.id == "mock-knit")
    chat.say(removed_ids=["mock-knit"])
    assert chat.cart_ids == ["mock-jacket"]
    assert [item.image_url for item in chat.state["disliked"]] == removed.product.image_urls
    assert removed.appearance and removed.appearance in chat.state["disliked"][0].description
    assert "Removed Ribbed knit" in chat.state["taste_profile"]
    chat.say("Keep going")
    assert chat.cart_ids == ["mock-jacket", "mock-linen"]
    proposed = [event.product_id for event in chat.events("proposal")]
    assert len(set(proposed)) == len(proposed)


def test_purchase_failure_can_be_retried(scripted_catalog):
    class Flaky(SimulatedCartTool):
        down = True
        keys = []

        def create_cart(self, retailer, items, *, idempotency_key):
            self.keys.append((retailer, idempotency_key))
            if self.down and retailer == "Mock Basics":
                raise CartToolError("offline")
            return super().create_cart(retailer, items, idempotency_key=idempotency_key)

    carts = Flaky(scripted_catalog)
    chat = Chat(scripted_catalog, carts=carts)
    chat.say("Go shopping")
    chat.say("Purchase my cart")
    assert chat.prompt["checkout"]["unavailable_retailers"] == ["Mock Basics"]
    carts.down = False
    chat.say("Retry")
    assert not chat.prompt["checkout"]["unavailable_retailers"]
    assert len(chat.prompt["checkout"]["checkout_links"]) == 2
    assert len(set(carts.keys)) == 2 < len(carts.keys)  # an unchanged cart reuses its key


def test_invalid_user_input_can_be_corrected():
    chat = Chat(style=None)
    chat.say("")
    assert "Send a message" in chat.prompt["error"]
    chat.say(removed_ids=["missing"])
    assert "current cart" in chat.prompt["error"]
    chat.say("Go shopping")
    assert chat.state["cart"]


@pytest.mark.parametrize(("budget", "size", "category", "reason"), [
    ("10", "M", "jacket", "budget_full"), ("100", "XXS", "dress", "catalog_exhausted"),
])
def test_search_and_budget_exhaustion(budget, size, category, reason):
    chat = Chat(user={**USER, "budget": budget, "size": size, "categories": {category: 1}})
    chat.say("Go shopping")
    assert not chat.state["cart"]
    assert chat.prompt["stop_reason"] == reason


def test_both_agents_receive_the_same_style_and_failed_appeal_is_final():
    calls = []

    class Recording(MockModel):
        def generate(self, **kwargs):
            calls.append(kwargs)
            response = super().generate(**kwargs)
            if kwargs["task"] == "critic_appeal":
                return replace(response, data={"approved": False, "reason": "The fit is still excessive."})
            return response

    style = StyleProfile(taste_profile="Olive vintage workwear", liked=[StyleReference(image_url="liked", description="Olive chore coat")],
                         disliked=[StyleReference(image_url="no", description="Neon parka")])
    chat = Chat(model=Recording(), user={**USER, "categories": {"jacket": 2}}, style=style)
    chat.say("Go shopping")
    assert chat.state["rejected_item_ids"] == {"mock-jacket"}
    proposing = next(call for call in calls if call["task"] == "shopper_propose")
    judging = next(call for call in calls if call["task"] == "critic_judge")
    assert proposing["images"] == judging["images"] == []
    for key in ("taste_profile", "liked_styles", "disliked_styles"):
        assert proposing["context"][key] == judging["context"][key]
    assert proposing["context"]["liked_styles"] == [{"description": "Olive chore coat"}]
    assert "appearance" in judging["context"]
    assert proposing["instructions"] != judging["instructions"]
    assert len(chat.events("appeal")) == len(chat.events("appeal_rejected")) == 1


def test_purchase_drops_unavailable_and_trim_always_progresses(scripted_catalog):
    class Repriced(SimulatedCartTool):
        def verify_item(self, item):
            if item.product.category == "jacket":
                return Verification(can_add=False)
            return Verification(product=item.product.model_copy(update={"price": Decimal("110")}), can_add=True)

    class UnhelpfulTrim(MockModel):
        def _respond(self, task, context):
            if task == "critic_trim":
                return {"remove_ids": ["unrecognized-product"]}
            return super()._respond(task, context)

    chat = Chat(scripted_catalog, model=UnhelpfulTrim(), carts=Repriced(scripted_catalog),
                user={**USER, "budget": "150", "categories": {"top": 1, "pants": 1, "jacket": 1}})
    chat.say("Go shopping")
    assert len(chat.cart_ids) == 3
    chat.say("Purchase my cart")
    assert len(chat.cart_ids) == 1
    assert cart_total(chat.state["cart"]) == Decimal("110")
    assert chat.events("budget_trim")


def test_agents_are_swappable_and_only_critic_approval_fills_the_cart():
    def propose(model, tool, style, constraints, cart, excluded, reason):
        product = next((p for p in tool.products.values() if p.id not in excluded and p.category == "top"), None)
        return ShopperTurn(proposal=Proposal(product=product, rationale="x")) if product else ShopperTurn(
            stop_reason="no_match")

    eager = SimpleNamespace(propose=propose, consider_appeal=lambda *args: None)
    harsh = SimpleNamespace(judge=lambda *args: CriticDecision(approved=False, reason="No"), trim=critic.trim)
    chat = Chat(agents=Agents(shopper=eager, critic=harsh))
    chat.say("Go shopping")
    assert chat.cart_ids == []
    tops = sum(product.category == "top" for product in mock_catalog().products.values())
    assert len(chat.events("rejected")) == tops
    assert chat.prompt["stop_reason"] == "no_match"
    assert Agents().shopper is shopper


def test_curator_recovers_from_bad_actions_and_cannot_loop_forever():
    base = Agents().curator

    class Stubborn:
        rewrite_profile = staticmethod(base.rewrite_profile)
        search_images = staticmethod(base.search_images)
        calls = 0

        def take_turn(self, model, style, context):
            self.calls += 1
            action = {"type": "teleport"} if self.calls == 1 else {"type": "purchase"}
            return CuratorTurn.model_validate({"action": action})

    stubborn = Stubborn()
    chat = Chat(agents=Agents(curator=stubborn), settings=Settings(max_curator_steps=3))
    assert stubborn.calls == 3
    assert "stuck" in chat.prompt["messages"][-1]["text"]
    failures = [message.text for message in chat.state["messages"] if message.role == "tool"]
    assert "Invalid action" in failures[0] and "cart is empty" in failures[1]


def test_go_shopping_button_shops_without_asking_the_curator_model(scripted_catalog):
    base = Agents().curator

    class NeverShops:
        rewrite_profile = staticmethod(base.rewrite_profile)
        search_images = staticmethod(base.search_images)
        shop_turns = 0

        def take_turn(self, model, style, context):
            self.shop_turns += any(m["text"] == "[Pressed Go shopping]" for m in context["messages"][-1:])
            return CuratorTurn.model_validate({"message": "Anything else?", "action": {"type": "reply"}})

    curator = NeverShops()
    chat = Chat(scripted_catalog, agents=Agents(curator=curator))
    chat.say("Go shopping")
    assert chat.cart_ids == []
    chat.say(shop=True)
    assert chat.cart_ids == ["mock-knit", "mock-jacket"]
    assert curator.shop_turns == 0
    chat.say(shop=True)
    assert any(message.text.startswith("shop failed: Every requested item")
               for message in chat.state["messages"] if message.role == "tool")


def test_each_image_is_viewed_once_and_only_by_view_tasks(scripted_catalog):
    calls = []

    class Recording(MockModel):
        def generate(self, **kwargs):
            calls.append(kwargs)
            return super().generate(**kwargs)

    chat = Chat(scripted_catalog, model=Recording(), style=None,
                user={**USER, "inspiration_images": ["https://x.test/upload.png"]})
    shown = chat.prompt["images"]
    assert len(shown) == 6
    chat.say("Show me more references", ratings=[
        {"image_url": shown[0]["image_url"], "approved": True, "reason": "Not the shoes"}])
    chat.say("Go shopping")
    chat.say("Purchase my cart")
    views = [call for call in calls if call["images"]]
    assert {call["task"] for call in views} == {"view_upload", "view_inspiration", "view_product"}
    assert all(len(call["images"]) == 1 for call in views)
    style_views = [call["images"][0].url for call in views if call["task"] != "view_product"]
    assert len(style_views) == len(set(style_views)) == 13
    product_views = [call["context"]["name"] for call in views if call["task"] == "view_product"]
    assert len(product_views) == len(set(product_views)) == len(chat.events("proposal"))
    proposing = next(call for call in calls if call["task"] == "shopper_propose")
    assert proposing["context"]["liked_styles"][-1]["user_reason"] == "Not the shoes"
    assert shown[0]["caption"] in proposing["context"]["liked_styles"][-1]["description"]


def test_mismatched_and_unreadable_images_are_skipped_for_good():
    class Picky(MockModel):
        seen = []

        def generate(self, **kwargs):
            if kwargs["task"] == "view_product":
                raise ModelError("unreadable")
            response = super().generate(**kwargs)
            if kwargs["task"] == "view_inspiration":
                self.seen.append(kwargs["images"][0].url)
                if len(self.seen) == 1:
                    raise ModelError("unreadable")
                return replace(response, data={"matches": False, "summary": "Wrong style", "description": None})
            return response

    model = Picky()
    chat = Chat(model=model, style=None)
    assert chat.prompt["images"] == []
    chat.say("Show me more references")
    assert len(model.seen) == len(set(model.seen)) == 12
    chat.say("Go shopping")
    assert chat.state["cart"] and not chat.state["cart"][0].appearance  # falls back to the listing
