import os
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from dotenv import load_dotenv


LIKED_LIMIT = 20
BOARD_SIZE = 6  # photos on the inspiration board
INSPIRATION_VIEW_LIMIT = 12  # images viewed per search
SEARCHES_PER_MESSAGE = 2  # inspiration searches per user message, so one message cannot run for minutes


@dataclass(frozen=True)
class Settings:
    max_curator_steps: int = 8
    max_proposals_per_trip: int = 15
    input_cost_per_million: float | None = None
    output_cost_per_million: float | None = None

    def __post_init__(self) -> None:
        if self.max_curator_steps <= 0:
            raise ValueError("CURATOR_MAX_STEPS must be positive.")
        if self.max_proposals_per_trip <= 0:
            raise ValueError("MAX_PROPOSALS_PER_TRIP must be positive.")
        for rate in (self.input_cost_per_million, self.output_cost_per_million):
            if rate is not None and (not isfinite(rate) or rate < 0):
                raise ValueError("Model cost rates must be finite and nonnegative.")

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(Path(__file__).resolve().parents[2] / ".env")
        input_cost = os.getenv("LLM_INPUT_COST_PER_MILLION")
        output_cost = os.getenv("LLM_OUTPUT_COST_PER_MILLION")
        return cls(
            max_curator_steps=int(os.getenv("CURATOR_MAX_STEPS") or "8"),
            max_proposals_per_trip=int(os.getenv("MAX_PROPOSALS_PER_TRIP") or "15"),
            input_cost_per_million=float(input_cost) if input_cost else None,
            output_cost_per_million=float(output_cost) if output_cost else None,
        )

    @property
    def recursion_limit(self) -> int:
        # LangGraph's step limit, a backstop only. Shopping is capped by max_proposals_per_trip,
        # which ends a trip long before this (about five steps per proposal).
        return 10_000
