import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

from app import make_handler
from config import Settings
from demo import build_demo_graph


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

            def post(path, payload):
                status, data = call("POST", path, payload)
                assert status == 200
                events = [json.loads(line) for line in data.splitlines()]
                assert events[0]["type"] == "progress"
                assert events[-1]["type"] == "result", events
                return events[-1]

            assert b"Style &amp; Cart" in call("GET", "/")[1]
            assert b"renderIntake" in call("GET", "/app.js")[1]
            first = post("/api/start", {"inspiration_text": "Neutral workwear", "categories": {"top": 1},
                                        "budget": "50.00", "size": "M"})
            assert first["prompt"]["kind"] == "style_feedback"

            def resume(stage, answer):
                return {"session_id": stage["session_id"], "interrupt_id": stage["interrupt_id"], "answer": answer}

            invalid = post("/api/resume", resume(first, {"ratings": [], "confirmed": True}))
            assert "Approve or deny each" in invalid["prompt"]["error"]
            ratings = [{"image_url": image["image_url"], "approved": True} for image in invalid["prompt"]["images"]]
            review = post("/api/resume", resume(invalid, {"ratings": ratings, "confirmed": True}))
            assert review["prompt"]["kind"] == "cart_review"
            assert call("POST", "/api/resume", resume(first, {"ratings": ratings, "confirmed": True}))[0] == 409
            decision = post("/api/resume", resume(review, {"removed_ids": []}))
            checkout = post("/api/resume", resume(decision, {"action": "purchase"}))
            assert checkout["prompt"]["simulated"]
            link = next(iter(checkout["prompt"]["links"].values()))
            assert b"Simulated checkout" in call("GET", link)[1]
        finally:
            server.shutdown()
            worker.join(timeout=5)
