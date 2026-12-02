import os
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from dotenv import load_dotenv


LIKED_LIMIT = 20
BOARD_SIZE = 6  # photos on the inspiration board
INSPIRATION_VIEW_LIMIT = 12  # images viewed per search


@dataclass(frozen=True)
class Settings:
    shopping_time_seconds: float | None = None
    shopping_token_limit: int | None = None
    max_proposals_per_window: int = 20
    max_curator_steps: int = 8
    input_cost_per_million: float | None = None
    output_cost_per_million: float | None = None

    def __post_init__(self) -> None:
        if self.shopping_time_seconds is not None and (
            not isfinite(self.shopping_time_seconds) or self.shopping_time_seconds <= 0
        ):
            raise ValueError("SHOPPING_TIME_SECONDS must be positive.")
        if self.shopping_token_limit is not None and self.shopping_token_limit <= 0:
            raise ValueError("SHOPPING_TOKEN_LIMIT must be positive.")
        if self.max_proposals_per_window <= 0:
            raise ValueError("SHOPPING_MAX_PROPOSALS must be positive.")
        if self.max_curator_steps <= 0:
            raise ValueError("CURATOR_MAX_STEPS must be positive.")
        for rate in (self.input_cost_per_million, self.output_cost_per_million):
            if rate is not None and (not isfinite(rate) or rate < 0):
                raise ValueError("Model cost rates must be finite and nonnegative.")

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(Path(__file__).resolve().parents[2] / ".env")
        seconds = os.getenv("SHOPPING_TIME_SECONDS")
        tokens = os.getenv("SHOPPING_TOKEN_LIMIT")
        input_cost = os.getenv("LLM_INPUT_COST_PER_MILLION")
        output_cost = os.getenv("LLM_OUTPUT_COST_PER_MILLION")
        return cls(
            shopping_time_seconds=float(seconds) if seconds else None,
            shopping_token_limit=int(tokens) if tokens else None,
            max_proposals_per_window=int(os.getenv("SHOPPING_MAX_PROPOSALS") or "20"),
            max_curator_steps=int(os.getenv("CURATOR_MAX_STEPS") or "8"),
            input_cost_per_million=float(input_cost) if input_cost else None,
            output_cost_per_million=float(output_cost) if output_cost else None,
        )

    @property
    def recursion_limit(self) -> int:
        # LangGraph's safety limit sits above the finite shopping window.
        return 10 * self.max_proposals_per_window + 100
