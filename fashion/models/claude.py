"""MultimodalModel adapter for the Claude API. The SDK reads ANTHROPIC_API_KEY."""

import base64
import json
import os
from typing import Any
from urllib.parse import urlsplit

import anthropic
import httpx

from fashion.models.base import ImageInput, ModelError, ModelResponse


# The only model this repository uses. Changing it is a team decision (see docs/authoritative/plan.md).
MODEL = "claude-haiku-5-5"


# Many sites refuse the API's own image fetcher, so web images are downloaded here first, the way a browser
# would, and sent as bytes. A failed download falls back to sending the URL.
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0 Safari/537.36",
    "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
}
MAX_IMAGE_BYTES = 3_750_000  # 5 MB once base64-encoded, the API's per-image limit
SIGNATURES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"GIF8": "image/gif"}


def _media_type(data: bytes) -> str | None:
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return next((kind for signature, kind in SIGNATURES.items() if data.startswith(signature)), None)


def _download(url: str, http: httpx.Client) -> dict[str, Any] | None:
    host = urlsplit(url).hostname or ""
    if urlsplit(url).scheme != "https" or host == "localhost" or host.replace(".", "").isdigit() or ":" in host:
        return None  # public web images only
    try:
        with http.stream("GET", url, headers=BROWSER_HEADERS) as response:
            if response.status_code != 200:
                return None
            data = b""
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_IMAGE_BYTES:
                    return None
    except httpx.HTTPError:
        return None
    media_type = _media_type(data)
    if media_type is None:
        return None
    return {"type": "base64", "media_type": media_type, "data": base64.b64encode(data).decode()}


def _image(url: str, http: httpx.Client) -> dict[str, Any]:
    if url.startswith("data:"):
        header, data = url.split(",", 1)
        media_type = header.removeprefix("data:").removesuffix(";base64")
        return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
    return {"type": "image", "source": _download(url, http) or {"type": "url", "url": url}}


class ClaudeModel:
    def __init__(self, effort: str | None = None, client: anthropic.Anthropic | None = None,
                 http: httpx.Client | None = None) -> None:
        self.effort = effort or os.getenv("ANTHROPIC_EFFORT") or "medium"
        self.client = client or anthropic.Anthropic(timeout=120.0)
        self.http = http or httpx.Client(timeout=10.0, follow_redirects=True)

    def generate(self, *, task: str, instructions: str, context: dict[str, Any], images: list[ImageInput],
                 response_schema: dict[str, Any]) -> ModelResponse:
        content: list[dict[str, Any]] = []
        for image in images:
            content += [{"type": "text", "text": f"Image ({image.role}):"}, _image(image.url, self.http)]
        content.append({"type": "text", "text": json.dumps(context, default=str)})
        try:
            response = self.client.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=instructions,
                messages=[{"role": "user", "content": content}],
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": anthropic.transform_schema(response_schema)},
                },
            )
        except anthropic.BadRequestError as exc:  # includes images the API cannot read
            raise ModelError(f"{task} was rejected: {exc}") from exc
        if response.stop_reason != "end_turn":
            raise ModelError(f"{task} stopped early: {response.stop_reason}.")
        text = "".join(block.text for block in response.content if block.type == "text")
        return ModelResponse(json.loads(text), input_tokens=response.usage.input_tokens,
                             output_tokens=response.usage.output_tokens)
