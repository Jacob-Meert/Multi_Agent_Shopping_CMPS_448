"""Framework-free local web demo for the LangGraph workflow."""

import argparse
import json
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4

from langgraph.types import Command

from config import Settings
from demo import build_demo_graph
from graph import session_config
from schemas import UserInput
from tools.constraints import cart_total


WEB = Path(__file__).resolve().parent / "web"
MAX_REQUEST_BYTES = 10 * 1024 * 1024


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

            emit({"type": "progress", "message": "Working on your request…"})
            try:
                for updates in graph.stream(data, config, stream_mode="updates"):
                    for node in updates:
                        message = {
                            "curator_search": "Looking for style references…",
                            "shopper_propose": "Shopper is exploring the catalog…",
                            "critic_judge": "Critic is reviewing proposals…",
                            "critic_appeal": "Critic is reviewing an appeal…",
                            "purchaser_verify": "Purchaser is verifying your cart…",
                        }.get(node)
                        if message:
                            emit({"type": "progress", "message": message})
                snapshot = graph.get_state(config)
                if snapshot.interrupts:
                    pending = snapshot.interrupts[0]
                    emit({"type": "result", "session_id": session_id,
                          "interrupt_id": pending.id, "prompt": pending.value})
                else:
                    values = snapshot.values
                    result = values["checkout_result"]
                    emit({
                        "type": "result", "session_id": session_id,
                        "prompt": {
                            "kind": "checkout",
                            "cart": [item.model_dump(mode="json") for item in values["cart"]],
                            "total": str(cart_total(values["cart"])),
                            "simulated": result.simulated,
                            "links": result.checkout_links,
                            "unavailable": result.unavailable_retailers,
                        },
                    })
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
                    config = session_config(settings, session_id, len(snapshot.values["cart"]))
                    data = Command(resume={pending[0].id: body["answer"]})
                self._run(data, session_id, config)

    return DemoHandler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    settings = Settings.from_env()
    graph = build_demo_graph(settings)
    with ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(graph, settings)) as server:
        print(f"Mock shopping workflow at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
