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
from fashion.pipeline.graph import _action_issue, build_graph, session_config
from fashion.models.base import ModelError
from fashion.core.schemas import CriticDecision, CuratorTurn, InspirationImage, Message, Proposal, SearchInspiration, StyleProfile, StyleReference, Verification
from fashion.providers.carts import CartToolError, SimulatedCartTool
from fashion.core.rules import cart_total
from fashion.core.state import style_from
from fashion.providers.images import ImageSearchError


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
    assert len(shown) == 6
    chat.say("Refine the search")
    assert "board is full" in chat.prompt["messages"][-1]["text"]
    gone = {image["image_url"] for image in shown[:2]}
    chat.say("Refine the search", removed_images=[*gone, "https://x.test/already-gone"])
    board = [image["image_url"] for image in chat.prompt["images"]]
    assert len(board) == 6 and gone.isdisjoint(board)
    assert board[:4] == [image["image_url"] for image in shown[2:]]  # kept photos stay
    chat.say("I prefer zzz")
    assert "zzz" in chat.state["taste_profile"]

    chat.say("Go shopping", style_confirmed=True)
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


def test_cart_removals_leave_the_style_alone_and_are_refilled_only_when_shopping_again(scripted_catalog):
    chat = Chat(scripted_catalog)
    chat.say("Go shopping")
    profile, style = chat.state["taste_profile"], style_from(chat.state)
    chat.say(removed_ids=["mock-knit"])
    assert chat.cart_ids == ["mock-jacket"]
    assert chat.state["taste_profile"] == profile and style_from(chat.state) == style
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
    chat.say("Go shopping", style_confirmed=True)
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

    style = StyleProfile(taste_profile="Olive vintage workwear", liked=[StyleReference(image_url="liked", description="Olive chore coat")])
    chat = Chat(model=Recording(), user={**USER, "categories": {"jacket": 2}}, style=style)
    chat.say("Go shopping")
    assert chat.state["rejected_item_ids"] == {"mock-jacket"}
    proposing = next(call for call in calls if call["task"] == "shopper_propose")
    judging = next(call for call in calls if call["task"] == "critic_judge")
    assert proposing["images"] == judging["images"] == []
    for key in ("taste_profile", "liked_styles"):
        assert proposing["context"][key] == judging["context"][key]
    assert proposing["context"]["liked_styles"][0] == {"description": "Olive chore coat"}
    assert len(proposing["context"]["liked_styles"]) == 7  # the board photos the user kept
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
    chat = Chat(agents=Agents(shopper=eager, critic=harsh), settings=Settings(max_proposals_per_trip=1000))
    chat.say("Go shopping")
    assert chat.cart_ids == []
    tops = sum(product.category == "top" for product in mock_catalog().products.values())
    assert len(chat.events("rejected")) == tops
    assert chat.prompt["stop_reason"] == "no_match"
    assert Agents().shopper is shopper


def test_proposal_cap_ends_a_trip_and_keep_going_continues_it():
    def propose(model, tool, style, constraints, cart, excluded, reason):
        product = next((p for p in tool.products.values() if p.id not in excluded and p.category == "top"), None)
        return ShopperTurn(proposal=Proposal(product=product, rationale="x")) if product else ShopperTurn(
            stop_reason="no_match")

    eager = SimpleNamespace(propose=propose, consider_appeal=lambda *args: None)
    harsh = SimpleNamespace(judge=lambda *args: CriticDecision(approved=False, reason="No"), trim=critic.trim)
    chat = Chat(agents=Agents(shopper=eager, critic=harsh), settings=Settings(max_proposals_per_trip=4))
    chat.say("Go shopping")
    assert len(chat.events("rejected")) == 4
    assert chat.prompt["stop_reason"] == "attempts_used"
    assert "limit of tries" in chat.prompt["messages"][-1]["text"]
    chat.say("keep going")
    rejected = [event.product_id for event in chat.events("rejected")]
    assert len(rejected) == len(set(rejected)) == 8
    assert chat.prompt["stop_reason"] == "attempts_used"


def test_a_finished_trip_is_never_silent_even_if_the_curator_says_nothing():
    base = Agents().curator

    class Quiet:
        rewrite_profile = staticmethod(base.rewrite_profile)
        search_images = staticmethod(base.search_images)

        def take_turn(self, model, style, context):
            turn = base.take_turn(model, style, context)
            return turn.model_copy(update={"message": ""}) if context["messages"][-1]["text"].startswith("shop:") else turn

    def propose(model, tool, style, constraints, cart, excluded, reason):
        product = next((p for p in tool.products.values() if p.id not in excluded and p.category == "top"), None)
        return ShopperTurn(proposal=Proposal(product=product, rationale="x"))

    eager = SimpleNamespace(propose=propose, consider_appeal=lambda *args: None)
    harsh = SimpleNamespace(judge=lambda *args: CriticDecision(approved=False, reason="No"), trim=critic.trim)
    chat = Chat(agents=Agents(curator=Quiet(), shopper=eager, critic=harsh), settings=Settings(max_proposals_per_trip=3))
    chat.say("Go shopping")
    text = chat.prompt["messages"][-1]["text"]
    report = next(m.text for m in reversed(chat.state["messages"]) if m.text.startswith("shop:"))
    assert report.endswith("Recent Critic rejection reasons: No")
    assert chat.prompt["messages"][-1]["role"] == "curator"
    assert "I tried 3 items this trip" in text and "Nothing has been added" in text and "keep going" in text


def test_budget_can_change_in_chat_and_purchase_trims_to_it():
    chat = Chat()
    chat.say("Go shopping", style_confirmed=True)
    total = cart_total(chat.state["cart"])
    assert len(chat.cart_ids) == 2 and total > 60
    chat.say("My budget is now $60")
    assert chat.state["budget"] == Decimal("60") and len(chat.cart_ids) == 2  # recorded without shopping
    assert "set_constraints: recorded budget $60 total" in [m.text for m in chat.state["messages"]][-2]
    chat.say("Purchase my cart")
    assert chat.events("budget_trim") and cart_total(chat.state["cart"]) <= Decimal("60")


def test_keep_going_with_the_remaining_budget_keeps_the_total_budget():
    base = Agents().curator

    class Literal:
        rewrite_profile = staticmethod(base.rewrite_profile)
        search_images = staticmethod(base.search_images)

        def take_turn(self, model, style, context):
            turn = base.take_turn(model, style, context)
            if turn.action.type == "shop" and context["cart"]:  # pass what is left, as the live model once did
                left = Decimal(context["budget"]) - Decimal(context["total"])
                turn = turn.model_copy(update={"action": turn.action.model_copy(update={"budget": left})})
            return turn

    chat = Chat(agents=Agents(curator=Literal()), settings=Settings(max_proposals_per_trip=1))
    chat.say("Go shopping", style_confirmed=True)
    assert chat.cart_ids and chat.state["budget"] == Decimal("120")
    chat.say("keep going")
    assert chat.state["budget"] == Decimal("120")


def test_proposal_cap_must_be_positive():
    with pytest.raises(ValueError, match="MAX_PROPOSALS_PER_TRIP"):
        Settings(max_proposals_per_trip=0)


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
    chat.say("Refine the search", removed_images=[shown[0]["image_url"]])
    chat.say("Go shopping", style_confirmed=True)
    chat.say("Purchase my cart")
    views = [call for call in calls if call["images"]]
    assert {call["task"] for call in views} == {"view_upload", "view_inspiration", "view_product"}
    assert all(len(call["images"]) == 1 for call in views)
    style_views = [call["images"][0].url for call in views if call["task"] != "view_product"]
    assert len(style_views) == len(set(style_views)) == 8  # one upload, six photos, one replacement
    product_views = [call["context"]["name"] for call in views if call["task"] == "view_product"]
    assert len(product_views) == len(set(product_views)) == len(chat.events("proposal"))
    proposing = next(call for call in calls if call["task"] == "shopper_propose")
    liked = str(proposing["context"]["liked_styles"])
    assert len(proposing["context"]["liked_styles"]) == 7 and shown[1]["caption"] in liked
    for call in calls:  # an X'd photo is gone, not a negative example
        assert "disliked_styles" not in call["context"]
    assert shown[0]["caption"] not in liked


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
    chat.say("Refine the search")
    assert len(model.seen) == len(set(model.seen)) == 12
    chat.say("Go shopping", style_confirmed=True)
    assert chat.state["cart"] == []  # an item nobody could see is never recommended


def test_shopper_can_decline_after_viewing_and_never_views_twice(scripted_catalog):
    class Declining(MockModel):
        views = []

        def generate(self, **kwargs):
            response = super().generate(**kwargs)
            if kwargs["task"] == "view_product":
                self.views.append(kwargs["context"]["name"])
                if len(self.views) == 1:
                    return replace(response, data={"promising": False, "reason": "Wrong cut", "description": None})
            return response

    class NoJackets(SimulatedCartTool):
        def verify_item(self, item):
            return (Verification(can_add=False) if item.product.category == "jacket" else super().verify_item(item))

    model = Declining()
    chat = Chat(scripted_catalog, model=model, carts=NoJackets(scripted_catalog))
    chat.say("Go shopping")
    assert model.views[0] not in {item.product.name for item in chat.state["cart"]}
    chat.say("Purchase my cart")
    chat.say("Keep going")
    assert len(model.views) == len(set(model.views))


def test_chat_text_alone_supplies_items_size_and_budget():
    chat = Chat(style=None, user={"inspiration_text": "I like neutral workwear"})
    chat.say("Go shopping", style_confirmed=True)
    assert "What should I look for" in chat.prompt["messages"][-1]["text"]
    assert chat.prompt["budget"] is None
    chat.say("a top and a jacket in size M, go shopping")
    assert len(chat.cart_ids) == 2 and chat.state["size"] == "M" and chat.state["budget"] is None
    chat.say("Purchase my cart")
    assert chat.prompt["checkout"]["checkout_links"]


def test_store_carts_always_match_the_app_cart(scripted_catalog):
    class Failing(SimulatedCartTool):
        down = False

        def update_cart(self, cart, items):
            if self.down:
                raise CartToolError("offline")
            return super().update_cart(cart, items)

    def stores():
        return {item.product.id for cart in chat.state["retailer_carts"].values() for item in cart.items}

    carts = Failing(scripted_catalog)
    chat = Chat(scripted_catalog, carts=carts)
    chat.say("Go shopping")  # no purchase needed
    assert stores() == set(chat.cart_ids) and len(chat.cart_ids) == 2
    carts.down = True
    chat.say(removed_ids=["mock-knit"])
    assert chat.prompt["unsynced_stores"] and "mock-knit" in stores()
    carts.down = False
    chat.say("Purchase my cart")  # retried before any link is shown
    assert not chat.prompt["unsynced_stores"] and stores() == set(chat.cart_ids) == {"mock-jacket"}
    chat.say(removed_ids=["mock-jacket"])
    assert stores() == set() and chat.prompt["checkout"] is None


def test_only_the_button_confirms_the_style_and_starts_shopping():
    chat = Chat(style=None, user={"inspiration_text": "Neutral workwear. I need a top and a jacket in size M under $120"})
    assert chat.prompt["style_confirmed"] is False and chat.prompt["images"]
    chat.say("My style is confirmed, go shopping")
    assert not chat.state["cart"] and "Press Go shopping" in chat.prompt["messages"][-1]["text"]
    chat.say("I prefer olive")  # keeps refining
    assert "olive" in chat.state["taste_profile"] and not chat.state["cart"]
    chat.say(style_confirmed=True)  # the button alone is enough
    assert len(chat.cart_ids) == 2 and chat.prompt["style_confirmed"] is True
    assert (chat.state["size"], chat.state["budget"]) == ("M", Decimal("120"))
    chat.say("go shopping for 1 pants with a budget of 300")  # stays confirmed
    assert len(chat.cart_ids) == 3


def test_code_blocks_shopping_before_confirmation():
    class Eager(MockModel):
        def _curator_turn(self, context):
            if context["messages"][-1]["role"] == "tool":
                return {"action": {"type": "reply"}}
            return {"action": {"type": "shop", "items": [{"category": "top", "count": 1}]}}

    chat = Chat(model=Eager(), style=None)
    assert not chat.state["cart"] and not chat.events("proposal")
    assert "Go shopping" in next(m.text for m in chat.state["messages"] if m.role == "tool")


def test_photos_stream_as_approved_and_only_open_spots_are_viewed():
    class Picky(MockModel):
        views = 0

        def generate(self, **kwargs):
            response = super().generate(**kwargs)
            if kwargs["task"] == "view_inspiration":
                Picky.views += 1
                if "soft neutrals" in kwargs["context"]["caption"].lower():
                    return replace(response, data={"matches": False, "summary": "No", "description": None})
            return response

    products = mock_catalog()
    carts = SimulatedCartTool(products)
    graph = build_graph(model=Picky(), products=products, images=MockImageSearch(), verification=carts,
                        retailer_carts=carts)
    config = session_config(Settings(), "stream")
    shown = [chunk["inspiration"] for chunk in graph.stream(USER, config, stream_mode="custom")]
    board = graph.get_state(config).values["board"]
    assert [image["image_url"] for image in shown] == [image.image_url for image in board]
    assert all(image["description"] for image in shown) and Picky.views == len(board) == 6
    graph.invoke(Command(resume={"text": "Refine the search", "removed_images": [board[0].image_url]}), config)
    after = graph.get_state(config).values["board"]
    assert len(after) == 6 and Picky.views == 8  # one open spot: one photo declined, then one approved


def test_every_search_asks_for_aesthetic_outfits_and_failure_keeps_the_chat():
    class Broken:
        queries = []

        def search(self, query, exclude_urls):
            self.queries.append(query)
            raise ImageSearchError("Image search is unavailable.")

    products = mock_catalog()
    carts = SimulatedCartTool(products)
    broken = Broken()
    graph = build_graph(model=MockModel(), products=products, images=broken, verification=carts, retailer_carts=carts)
    state = graph.invoke({"inspiration_text": "Olive workwear. I need a jacket in size M under $150"},
                         session_config(Settings(), "broken"))
    assert broken.queries == ["Olive workwear aesthetic clothing outfit"]
    assert state["__interrupt__"][0].value["images"] == []
    assert any("unavailable" in message.text for message in state["messages"])


def test_photos_a_site_refuses_are_skipped_without_another_copy_and_are_not_counted():
    class Refused(MockModel):
        urls = []

        def generate(self, **kwargs):
            if kwargs["task"] == "view_inspiration":
                self.urls.append(kwargs["images"][0].url)
                if len(self.urls) <= 2:
                    raise ModelError("disallowed by robots.txt")
            return super().generate(**kwargs)

    class Ten:
        def search(self, query, exclude_urls):
            return [InspirationImage(image_url=f"https://x.test/{n}.jpg", source_url="https://x.test", caption="Olive",
                                     thumbnail_url=f"https://t.test/{n}.jpg") for n in range(10)]

    products = mock_catalog()
    carts = SimulatedCartTool(products)
    graph = build_graph(model=Refused(), products=products, images=Ten(), verification=carts, retailer_carts=carts)
    state = graph.invoke(USER, session_config(Settings(), "refused"))
    assert len(state["board"]) == 6 and len(Refused.urls) == 8
    assert not [url for url in Refused.urls if "t.test" in url]


def test_curator_can_remove_board_photos_by_number():
    class Clearing(MockModel):
        def _curator_turn(self, context):
            if context["messages"][-1]["text"] == "Drop the first photo":
                return {"action": {"type": "remove_images", "numbers": [1]}}
            return super()._curator_turn(context)

    chat = Chat(model=Clearing(), style=None)
    first = chat.prompt["images"][0]["image_url"]
    chat.say("Drop the first photo")
    assert len(chat.prompt["images"]) == 5 and first not in str(chat.prompt["images"])


def test_a_short_answer_reaches_the_profile_before_confirmation():
    chat = Chat(style=None)
    chat.say("Menswear")  # the Curator only replies, without choosing update_profile
    assert "Menswear" in chat.state["taste_profile"]
    chat.say(style_confirmed=True)
    confirmed = chat.state["taste_profile"]
    chat.say("Go shopping for 1 pants, no rush")
    assert chat.state["taste_profile"] == confirmed


def test_the_button_alone_shops_again_and_removed_photos_alone_refine_the_search():
    chat = Chat(style=None, user={"inspiration_text": "Neutral workwear. I need a top and a jacket in size M"})
    gone = chat.prompt["images"][0]["image_url"]
    chat.say(removed_images=[gone])
    board = [image["image_url"] for image in chat.prompt["images"]]
    assert len(board) == 6 and gone not in board
    chat.say(style_confirmed=True)
    assert len(chat.cart_ids) == 2
    removed = chat.cart_ids[0]
    chat.say(removed_ids=[removed])
    assert len(chat.cart_ids) == 1
    chat.say(style_confirmed=True)  # refills the open request
    assert len(chat.cart_ids) == 2 and removed not in chat.cart_ids


def test_inspiration_searches_are_capped_per_user_message():
    search = SearchInspiration(type="search_inspiration", query="olive workwear aesthetic clothing outfit")
    said = [Message(role="user", text="more"), Message(role="tool", text="search_inspiration: added 0")]
    assert _action_issue({"board": [], "messages": said}, search) is None
    twice = said + [Message(role="tool", text="search_inspiration: added 1")]
    assert "already searched 2 times" in _action_issue({"board": [], "messages": twice}, search)
    assert _action_issue({"board": [], "messages": twice + [Message(role="user", text="again")]}, search) is None
