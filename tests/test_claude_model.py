import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from fashion.models.claude import ClaudeModel
from fashion.models.base import ImageInput, ModelError
from fashion.core.schemas import CuratorTurn


def fake_client(stop_reason="end_turn"):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        data = {"message": "Going", "action": {"type": "shop", "items": [{"category": "top", "count": 2}]}}
        return SimpleNamespace(stop_reason=stop_reason, usage=SimpleNamespace(input_tokens=7, output_tokens=3),
                               content=[SimpleNamespace(type="thinking"),
                                        SimpleNamespace(type="text", text=json.dumps(data))])
    return SimpleNamespace(messages=SimpleNamespace(create=create)), calls


PNG = b"\x89PNG\r\n\x1a\nrest"
fetched = []


def web(request):
    fetched.append(str(request.url))
    if request.url.host == "open.test":
        return httpx.Response(200, content=PNG, headers={"Content-Type": "application/octet-stream"})
    return httpx.Response(403)


def ask(client, images=None):
    return ClaudeModel(client=client, http=httpx.Client(transport=httpx.MockTransport(web))).generate(
        task="curator_turn", instructions="Curate", context={"size": "M"},
        images=images or [ImageInput("data:image/png;base64,AAAA", "liked"), ImageInput("https://x.test/a.jpg", "denied")],
        response_schema=CuratorTurn.model_json_schema())


def test_web_images_are_downloaded_and_sent_as_bytes():
    client, calls = fake_client()
    fetched.clear()
    ask(client, [ImageInput("https://open.test/a.jpg", "inspiration"), ImageInput("https://127.0.0.1/a.png", "local")])
    sources = [block["source"] for block in calls[0]["messages"][0]["content"] if block["type"] == "image"]
    assert sources[0] == {"type": "base64", "media_type": "image/png", "data": base64.b64encode(PNG).decode()}
    assert sources[1] == {"type": "url", "url": "https://127.0.0.1/a.png"}  # never fetched from a local address
    assert fetched == ["https://open.test/a.jpg"]


def test_request_images_schema_and_usage():
    client, calls = fake_client()
    reply = ask(client)
    assert CuratorTurn.model_validate(reply.data).action.items[0].count == 2
    assert (reply.input_tokens, reply.output_tokens) == (7, 3)
    sources = [block["source"] for block in calls[0]["messages"][0]["content"] if block["type"] == "image"]
    assert sources == [{"type": "base64", "media_type": "image/png", "data": "AAAA"},
                       {"type": "url", "url": "https://x.test/a.jpg"}]
    schema = calls[0]["output_config"]["format"]["schema"]
    request = schema["$defs"]["ItemRequest"]
    assert set(request["properties"]) == {"category", "count"}  # survives the API's schema limits


@pytest.mark.parametrize("reason", ["refusal", "max_tokens"])
def test_unusable_response_raises(reason):
    with pytest.raises(ModelError, match=reason):
        ask(fake_client(reason)[0])


def test_only_haiku_is_used(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "other-model")
    client, calls = fake_client()
    ask(client)
    assert calls[0]["model"] == "claude-haiku-5-5"
