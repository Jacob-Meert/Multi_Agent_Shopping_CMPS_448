"""MultimodalModel adapter for the Claude API. The SDK reads ANTHROPIC_API_KEY."""

import json
import os
from typing import Any

import anthropic

from fashion.models.base import ImageInput, ModelError, ModelResponse


# The only model this repository uses. Changing it is a team decision (see docs/authoritative/plan.md).
MODEL = "claude-haiku-5-5"


def _image(url: str) -> dict[str, Any]:
    if url.startswith("data:"):
        header, data = url.split(",", 1)
        media_type = header.removeprefix("data:").removesuffix(";base64")
        return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
    return {"type": "image", "source": {"type": "url", "url": url}}


class ClaudeModel:
    def __init__(self, effort: str | None = None, client: anthropic.Anthropic | None = None) -> None:
        self.effort = effort or os.getenv("ANTHROPIC_EFFORT") or "medium"
        self.client = client or anthropic.Anthropic(timeout=120.0)

    def generate(self, *, task: str, instructions: str, context: dict[str, Any], images: list[ImageInput],
                 response_schema: dict[str, Any]) -> ModelResponse:
        content: list[dict[str, Any]] = []
        for image in images:
            content += [{"type": "text", "text": f"Image ({image.role}):"}, _image(image.url)]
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
