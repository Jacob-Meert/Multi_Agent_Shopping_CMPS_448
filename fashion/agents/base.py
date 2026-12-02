"""Agent contracts. Anything with these functions, including a module, can be passed to build_graph."""

from dataclasses import dataclass
from typing import Any, Protocol

from fashion.agents import critic, curator, shopper
from fashion.agents.shopper import ShopperTurn
from fashion.models.base import ModelSession
from fashion.core.schemas import Appeal, CartItem, CriticDecision, CuratorTurn, ImageFeedback, InspirationImage
from fashion.core.schemas import Proposal, ShoppingConstraints, StyleProfile, StyleReference, UserInput
from fashion.providers.images import ImageSearchTool
from fashion.providers.products import ProductSearchTool


class CuratorAgent(Protocol):
    def take_turn(self, model: ModelSession, style: StyleProfile, context: dict[str, Any]) -> CuratorTurn: ...

    def rewrite_profile(self, model: ModelSession, intake: UserInput, style: StyleProfile | None = None,
                        ratings: list[ImageFeedback] | None = None, removed: list[CartItem] | None = None,
                        note: str | None = None, uploads: list[StyleReference] | None = None) -> str: ...

    def search_images(self, tool: ImageSearchTool, query: str, style: StyleProfile,
                      reviewed: set[str]) -> list[InspirationImage]: ...


class ShopperAgent(Protocol):
    def propose(self, model: ModelSession, tool: ProductSearchTool, style: StyleProfile,
                constraints: ShoppingConstraints, cart: list[CartItem], excluded: set[str],
                last_rejection_reason: str | None) -> ShopperTurn: ...

    def consider_appeal(self, model: ModelSession, style: StyleProfile, constraints: ShoppingConstraints,
                        cart: list[CartItem], proposal: Proposal, reason: str) -> Appeal | None: ...


class CriticAgent(Protocol):
    def judge(self, model: ModelSession, style: StyleProfile, constraints: ShoppingConstraints,
              cart: list[CartItem], proposal: Proposal, appeal: Appeal | None = None,
              previous_rejection_reason: str | None = None) -> CriticDecision: ...

    def trim(self, model: ModelSession, style: StyleProfile, constraints: ShoppingConstraints,
             cart: list[CartItem]) -> list[CartItem]: ...


@dataclass(frozen=True)
class Agents:
    curator: CuratorAgent = curator
    shopper: ShopperAgent = shopper
    critic: CriticAgent = critic
