import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

from fashion.api.server import ACTIVITIES, cart_event, goodbye, make_handler, progress
from fashion.core.schemas import Message
from fashion.core.config import Settings
from fashion.demo import build_demo_graph


def test_local_web_api_streams_the_workflow_and_guards_stale_prompts():
    settings = Settings()
    handler = make_handler(build_demo_graph(settings), settings)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            def call(method, path, payload=None):
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                try:
                    connection.request(method, path, body=json.dumps(payload) if payload is not None else None,
                                       headers={"Content-Type": "application/json"})
                    response = connection.getresponse()
                    return response.status, response.read()
                finally:
                    connection.close()

            streamed = []
            agents = []
            last_events = []

            def post(path, payload):
                status, data = call("POST", path, payload)
                assert status == 200
                events = [json.loads(line) for line in data.splitlines()]
                assert events[0]["type"] == "progress"
                assert events[-1]["type"] == "result", events
                streamed.extend(event["image"] for event in events if event["type"] == "inspiration")
                agents.append([event["agent"] for event in events if event["type"] == "progress"])
                last_events[:] = events
                return events[-1]

            assert b"Style &amp; Cart" in call("GET", "/")[1]
            assert b"renderIntake" in call("GET", "/app.js")[1]
            first = post("/api/start", {"inspiration_text": "Neutral workwear", "categories": {"top": 1},
                                        "budget": "50.00", "size": "M"})
            assert first["prompt"]["kind"] == "chat"
            assert first["prompt"]["images"] == streamed

            def resume(stage, **answer):
                return {"session_id": stage["session_id"], "interrupt_id": stage["interrupt_id"], "answer": answer}

            invalid = post("/api/resume", resume(first, text=""))
            assert "Send a message" in invalid["prompt"]["error"]
            shopped = post("/api/resume", resume(invalid, text="Go shopping", style_confirmed=True))
            shopped_events = list(last_events)
            assert len(shopped["prompt"]["cart"]) == 1
            assert any(event["type"] == "message" and event["role"] == "curator" for event in shopped_events)
            working = agents[-1]
            assert working[0] == "Curator" and "Shopper" in working and "Critic" in working
            assert working.index("Shopper") < working.index("Critic")
            assert call("POST", "/api/resume", resume(first, text="Go shopping"))[0] == 409
            checkout = post("/api/resume", resume(shopped, text="Purchase my cart"))
            assert checkout["prompt"]["checkout"]["simulated"]
            finished = post("/api/resume", resume(checkout, text="I'm done"))
            assert finished["prompt"]["kind"] == "finished"
            link = next(iter(checkout["prompt"]["checkout"]["checkout_links"].values()))
            assert b"Simulated checkout" in call("GET", link)[1]
        finally:
            server.shutdown()
            worker.join(timeout=5)


def test_every_progress_label_names_a_real_graph_node():
    graph = build_demo_graph(Settings()).get_graph(xray=1)
    nodes = {name.split(":")[-1] for name in graph.nodes}
    assert set(ACTIVITIES) <= nodes


def test_shopping_progress_shows_the_try_count_and_cart_size():
    settings = Settings(max_proposals_per_trip=15)
    event = progress("shopper_propose", {"proposed_count": 3, "cart": [object()]}, settings)
    assert event["agent"] == "Shopper"
    assert event["message"].startswith("Try 4 of 15 · 1 item in the cart · searching")
    assert progress("critic_judge", {"proposed_count": 4, "cart": []}, settings)["message"].startswith("Try 4 of 15 · 0 items")
    assert progress("curator", {}, settings)["message"] == "Deciding what to do next…"
    assert progress("reply", {}, settings) is None


def test_no_op_steps_keep_the_previous_label():
    settings = Settings()
    assert progress("view_photos", {"taste_profile": "", "inspiration_images": []}, settings) is None
    assert progress("view_photos", {"taste_profile": "", "inspiration_images": ["data:x"]}, settings)
    assert progress("sync_store_carts", {"cart": []}, settings) is None
    assert progress("sync_store_carts", {"cart": [], "proposed_count": 1}, settings, shopping=True)


def test_the_finished_screen_never_echoes_the_users_message():
    said = [Message(role="curator", text="Here is your cart."), Message(role="user", text="bye!")]
    assert goodbye(said) == "Thanks for shopping! Your session has ended."
    assert goodbye(said + [Message(role="curator", text="Enjoy!")]) == "Enjoy!"


def test_the_cart_is_sent_only_when_it_changes():
    from decimal import Decimal
    from fashion.core.schemas import CartItem, Product
    tee = Product(id="tee", name="Tee", description="", category="shirt", price=Decimal("20"), sizes=["L"],
                  product_url="https://x.test/tee", retailer="X")
    shown: list[str] = []
    assert cart_event({"cart": []}, shown) is None and cart_event({"messages": []}, shown) is None
    event = cart_event({"cart": [CartItem(product=tee, size="L")]}, shown)
    assert event["type"] == "cart" and event["total"] == "20.00" and event["cart"][0]["product"]["id"] == "tee"
    assert cart_event({"cart": [CartItem(product=tee, size="L")]}, shown) is None
