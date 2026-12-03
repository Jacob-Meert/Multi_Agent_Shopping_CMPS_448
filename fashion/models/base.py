from dataclasses import dataclass
from typing import Any, Mapping, Protocol, TypeVar

from pydantic import Field

from fashion.core.config import Settings
from fashion.core.schemas import Record, StyleProfile, StyleReference


Response = TypeVar("Response", bound=Record)


class ModelError(RuntimeError):
    """The model returned no usable structured response."""


class ModelUsage(Record):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0)
    api_cost: float | None = Field(default=0.0, ge=0)
    tokens_complete: bool = True

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: "ModelUsage") -> "ModelUsage":
        cost = None
        if self.api_cost is not None and other.api_cost is not None:
            cost = self.api_cost + other.api_cost
        return ModelUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            model_calls=self.model_calls + other.model_calls,
            api_cost=cost,
            tokens_complete=self.tokens_complete and other.tokens_complete,
        )


@dataclass(frozen=True)
class ImageInput:
    url: str
    role: str


def reference_text(references: list[StyleReference]) -> list[dict[str, str]]:
    return [{"description": item.description} for item in references]


def style_text(style: StyleProfile) -> dict[str, Any]:
    return {"taste_profile": style.taste_profile, "liked_styles": reference_text(style.liked)}


@dataclass(frozen=True)
class ModelResponse:
    data: Mapping[str, Any]
    input_tokens: int | None = None
    output_tokens: int | None = None
    api_cost: float | None = None


class MultimodalModel(Protocol):
    def generate(
        self,
        *,
        task: str,
        instructions: str,
        context: dict[str, Any],
        images: list[ImageInput],
        response_schema: dict[str, Any],
    ) -> ModelResponse:
        """Send role-labelled images and return a structured response with usage if available."""
        ...


class ModelSession:
    """Measure calls for one graph node or one baseline run."""

    def __init__(self, model: MultimodalModel, settings: Settings) -> None:
        self.model = model
        self.settings = settings
        self.usage = ModelUsage()

    def ask(
        self,
        task: str,
        instructions: str,
        context: dict[str, Any],
        images: list[ImageInput],
        schema: type[Response],
    ) -> Response:
        try:
            reply = self.model.generate(
                task=task,
                instructions=instructions,
                context=context,
                images=images,
                response_schema=schema.model_json_schema(),
            )
        except (ModelError, ValueError):
            # A failed request still attempted a model call; its usage is unknown.
            self.usage = self.usage.add(ModelUsage(model_calls=1, api_cost=None, tokens_complete=False))
            raise
        tokens_complete = reply.input_tokens is not None and reply.output_tokens is not None
        input_tokens = reply.input_tokens or 0
        output_tokens = reply.output_tokens or 0
        cost = reply.api_cost
        input_rate = self.settings.input_cost_per_million
        output_rate = self.settings.output_cost_per_million
        if cost is None and tokens_complete and input_rate is not None and output_rate is not None:
            cost = (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000
        self.usage = self.usage.add(ModelUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model_calls=1,
            api_cost=cost,
            tokens_complete=tokens_complete,
        ))
        return schema.model_validate(dict(reply.data))
