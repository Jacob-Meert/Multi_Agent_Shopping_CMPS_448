"""Framework-free local web demo for the LangGraph workflow."""

import argparse
import json
import logging
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4

from langgraph.types import Command

from fashion.models.claude import MODEL, ClaudeModel
from fashion.core.config import Settings
from fashion.core.rules import cart_total
from fashion.demo import build_demo_graph
from fashion.providers.serper import SerperImageSearch
from fashion.providers.shop_mcp import ShopMCPTool
from fashion.pipeline.graph import session_config
from fashion.core.schemas import UserInput


WEB = Path(__file__).resolve().parents[2] / "frontend"
MAX_REQUEST_BYTES = 10 * 1024 * 1024

# Who is working, and on what, when each graph node starts. Nodes not listed (routing, bookkeeping,
# the reply interrupt) keep the previous label, so the spinner never names an agent that already finished.
ACTIVITIES = {
    "intake": ("Curator", "Reading your message…"),
    "view_photos": ("Curator", "Looking at your photos…"),
    "curator": ("Curator", "Deciding what to do next…"),
    "rewrite_profile": ("Curator", "Updating your style profile…"),
    "update_profile": ("Curator", "Updating your style profile…"),
    "search_inspiration": ("Curator", "Searching for inspiration photos…"),
    "remove_images": ("Curator", "Updating your inspiration board…"),
    "remove_items": ("Curator", "Updating your cart…"),
    "shopper_propose": ("Shopper", "Searching stores and viewing a product…"),
    "critic_judge": ("Critic", "Judging the Shopper's proposal…"),
    "shopper_appeal": ("Shopper", "Deciding whether to appeal…"),
    "critic_appeal": ("Critic", "Reviewing the Shopper's appeal…"),
    "sync_store_carts": ("Store carts", "Syncing store carts…"),
    "purchase": ("Curator", "Verifying your cart and preparing checkout links…"),
}
SHOPPING_STEPS = {"shopper_propose", "critic_judge", "shopper_appeal", "critic_appeal"}


def cart_event(state: dict, shown: list[str]) -> dict | None:
    """The cart, when it changed since the page last showed it, so items appear while shopping continues."""
    if "cart" not in state:
        return None
    ids = [item.product.id for item in state["cart"]]
    if ids == shown:
        return None
    shown[:] = ids
    return {"type": "cart", "cart": [item.model_dump(mode="json") for item in state["cart"]],
            "total": str(cart_total(state["cart"]))}


def progress(node: str, state: dict, settings: Settings, shopping: bool = False) -> dict | None:
    """The spinner label for a node that is starting, with the try count and cart size while shopping.

    Steps that do nothing this time keep the previous label: viewing photos when none were uploaded, and the
    store cart sync that runs after every message (it is labelled only after a Critic approval)."""
    if node not in ACTIVITIES:
        return None
    if node == "view_photos" and (state.get("taste_profile") or not state.get("inspiration_images")):
        return None
    if node == "sync_store_carts" and not shopping:
        return None
    agent, message = ACTIVITIES[node]
    if node in SHOPPING_STEPS and isinstance(state, dict) and "proposed_count" in state:
        attempt = state["proposed_count"] + (node == "shopper_propose")
        items = len(state.get("cart", []))
        message = (f"Try {attempt} of {settings.max_proposals_per_trip} · {items} item{'s' * (items != 1)} "
                   f"in the cart · {message[0].lower()}{message[1:]}")
    return {"type": "progress", "agent": agent, "message": message}


def goodbye(messages: list) -> str:
    """The Curator's last words this turn. Finishing without a message must not echo the user's own text."""
    for message in reversed(messages):
        if message.role == "user":
            break
        if message.role == "curator":
            return message.text
    return "Thanks for shopping! Your session has ended."


def make_handler(graph, settings: Settings) -> type[BaseHTTPRequestHandler]:
    # Serializing graph invocations prevents a stale browser submission from resuming twice.
    graph_lock = Lock()

    class DemoHandler(BaseHTTPRequestHandler):
        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: HTTPStatus, message: str) -> None:
            self._send(status, json.dumps({"error": message}).encode(), "application/json")

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            asset = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript")}.get(path)
            if asset:
                filename, content_type = asset
                self._send(HTTPStatus.OK, (WEB / filename).read_bytes(), content_type + "; charset=utf-8")
            elif path == "/demo-checkout":
                self._send(HTTPStatus.OK, b"Simulated checkout. No retailer cart or order was created.",
                           "text/plain; charset=utf-8")
            else:
                self._error(HTTPStatus.NOT_FOUND, "Page not found.")

        def _run(self, data, session_id: str, config: dict) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            connected = True

            def emit(event: dict) -> None:
                nonlocal connected
                if connected:
                    try:
                        self.wfile.write((json.dumps(event) + "\n").encode())
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        connected = False

            emit({"type": "progress", "agent": "Curator", "message": "Reading your message…"})
            said_before: dict[str, int] = {}  # Curator task id -> messages before it ran
            shown_cart: list[str] = []  # product IDs the page shows while shopping
            try:
                for namespace, mode, chunk in graph.stream(data, config, stream_mode=["tasks", "custom"],
                                                           subgraphs=True):
                    if mode == "custom":  # a photo the Curator just approved
                        emit({"type": "inspiration", "image": chunk["inspiration"]})
                    elif "input" in chunk:  # a node is starting
                        if chunk["name"] == "curator":
                            said_before[chunk["id"]] = len(chunk["input"]["messages"])
                        if event := progress(chunk["name"], chunk["input"], settings, shopping=bool(namespace)):
                            emit(event)
                        if namespace and (event := cart_event(chunk["input"], shown_cart)):
                            emit(event)
                    elif chunk["id"] in said_before and isinstance(chunk.get("result"), dict):
                        # Show the Curator's reply now instead of when the whole request ends.
                        for message in chunk["result"].get("messages", [])[said_before.pop(chunk["id"]):]:
                            if message.role == "curator":
                                emit({"type": "message", "role": "curator", "text": message.text})
                snapshot = graph.get_state(config)
                if snapshot.interrupts:
                    pending = snapshot.interrupts[0]
                    emit({"type": "result", "session_id": session_id,
                          "interrupt_id": pending.id, "prompt": pending.value})
                else:
                    emit({"type": "result", "session_id": session_id, "prompt": {
                        "kind": "finished", "message": goodbye(snapshot.values["messages"])}})
            except Exception:
                logging.exception("Local workflow failed")
                emit({"type": "error", "error": "The workflow failed. See the server console for details."})

        def do_POST(self) -> None:
            if self.path not in {"/api/start", "/api/resume"}:
                self._error(HTTPStatus.NOT_FOUND, "Endpoint not found.")
                return
            if self.headers.get_content_type() != "application/json":
                self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Send a JSON request.")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_REQUEST_BYTES:
                    self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Use fewer or smaller photos (10 MB request limit).")
                    return
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object.")
                if self.path == "/api/start":
                    data = UserInput.model_validate(body).model_dump()
                else:
                    if not all(isinstance(body.get(key), str) for key in ("session_id", "interrupt_id")):
                        raise ValueError("The request needs a session ID and interrupt ID.")
                    if not isinstance(body.get("answer"), dict):
                        raise ValueError("The request needs a JSON answer.")
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return

            with graph_lock:
                if self.path == "/api/start":
                    session_id = uuid4().hex
                    config = session_config(settings, session_id)
                else:
                    session_id = body["session_id"]
                    config = session_config(settings, session_id)
                    snapshot = graph.get_state(config)
                    pending = snapshot.interrupts
                    if not pending or pending[0].id != body["interrupt_id"]:
                        self._error(HTTPStatus.CONFLICT, "This prompt is no longer current. Start a new session.")
                        return
                    config = session_config(settings, session_id)
                    data = Command(resume={pending[0].id: body["answer"]})
                self._run(data, session_id, config)

    return DemoHandler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--mock", action="store_true", help="Use the scripted model and make no API calls.")
    parser.add_argument("--live", action="store_true", help="Use Shop MCP for real products and checkout links, and Serper for inspiration.")
    args = parser.parse_args()
    settings = Settings.from_env()
    model = None
    if os.getenv("ANTHROPIC_API_KEY") and not args.mock:
        model = ClaudeModel()
    serper_key = os.getenv("SERPER_API_KEY")
    images = SerperImageSearch(serper_key) if args.live and serper_key else None
    print(f"Model: {MODEL if model else 'scripted mock'}. Products: {'Shop MCP' if args.live else 'mock catalog'}. "
          f"Inspiration: {'Serper' if images else 'mock images'}")
    if args.live and not images:
        print("Set SERPER_API_KEY in .env for real inspiration photos.")
    graph = build_demo_graph(settings, model, ShopMCPTool() if args.live else None, images)
    with ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(graph, settings)) as server:
        print(f"Shopping workflow at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
