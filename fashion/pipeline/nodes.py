from collections.abc import Callable

from fashion.core.config import Settings
from fashion.models.base import ModelSession, MultimodalModel
from fashion.core.state import FashionState


ModelNode = Callable[[FashionState, ModelSession], FashionState]


def with_model(model: MultimodalModel, settings: Settings, node: ModelNode) -> Callable[[FashionState], FashionState]:
    """Give a node a model session and add its usage to the shared state."""
    def run(state: FashionState) -> FashionState:
        session = ModelSession(model, settings)
        update = node(state, session)
        usage = state["usage"].add(session.usage)
        return {**update, "usage": usage, "tokens_used": usage.total_tokens}
    return run
