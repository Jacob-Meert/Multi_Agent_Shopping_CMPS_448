"""Shopper/Critic subgraph. The Shopper drives; only a Critic approval adds an item to the cart."""

import logging
from time import monotonic

from langgraph.graph import END, START, StateGraph

from fashion.agents.base import CriticAgent, ShopperAgent
from fashion.agents.shopper import ShopperTurn
from fashion.core.config import Settings
from fashion.models.base import ModelSession, MultimodalModel
from fashion.pipeline.carts import sync_carts
from fashion.pipeline.nodes import with_model
from fashion.core.schemas import CartItem, Interaction
from fashion.core.state import FashionState, constraints_from, record_proposal, style_from
from fashion.core.rules import can_appeal, missing_categories, proposal_allowed
from fashion.providers.carts import RetailerCartTool
from fashion.providers.products import ProductSearchError, ProductSearchTool
from fashion.models.vision import view_product


def build_shopping_graph(*, model: MultimodalModel, shopper: ShopperAgent, critic: CriticAgent,
                         products: ProductSearchTool, retailer_carts: RetailerCartTool, settings: Settings,
                         inspect_product_images: bool = True):
    def start_shopping(state: FashionState) -> FashionState:
        return {"window_started_at": monotonic(), "proposed_count": 0, "stop_reason": None, "unavailable_item_ids": set(),
                "checkout_result": None, "current_proposal": None, "current_decision": None,
                "current_appeal": None}

    def shopper_propose(state: FashionState, session: ModelSession) -> FashionState:
        excluded = state["rejected_item_ids"] | state["unavailable_item_ids"] | state["removed_item_ids"]
        try:
            turn = shopper.propose(session, products, style_from(state), constraints_from(state),
                                   state["cart"], excluded, state["last_rejection_reason"])
        except ProductSearchError:
            logging.warning("Product search failed.", exc_info=True)
            turn = ShopperTurn(stop_reason="search_failed")
        update: FashionState = {
            "current_proposal": None, "current_decision": None, "current_appeal": None,
            "proposed_count": state["proposed_count"] + 1, "stop_reason": turn.stop_reason,
        }
        if turn.unavailable_id:
            update["unavailable_item_ids"] = state["unavailable_item_ids"] | {turn.unavailable_id}
        if turn.proposal:
            proposal = turn.proposal
            product = proposal.product
            if not proposal_allowed(product.id, state["cart"], excluded):
                raise ValueError("The Shopper returned a duplicate or excluded product.")
            if inspect_product_images:
                appearance = state["appearances"].get(product.id)
                if appearance is None:
                    events = list(state["interactions"])
                    view = view_product(session, product, style_from(state), state.get("request", ""), events=events)
                    update["interactions"] = events
                    if not view.promising or view.description is None:
                        update["rejected_item_ids"] = state["rejected_item_ids"] | {product.id}
                        update["last_rejection_reason"] = f"Declined {product.name} after viewing: {view.reason}"
                        return update
                    appearance = view.description.render()
                    update["appearances"] = {**state["appearances"], product.id: appearance}
                proposal = proposal.model_copy(update={"appearance": appearance})
            update["current_proposal"] = proposal
            update["interactions"] = update.get("interactions", state["interactions"]) + [record_proposal(product)]
        return update

    def judge(state: FashionState, session: ModelSession, *, final: bool) -> FashionState:
        proposal = state["current_proposal"]
        assert proposal is not None
        initial = state["current_decision"] if final else None
        decision = critic.judge(
            session, style_from(state), constraints_from(state), state["cart"], proposal,
            state["current_appeal"] if final else None, initial.reason if initial else None,
        )
        product = proposal.product
        event = ("appeal_" if final else "") + ("approved" if decision.approved else "rejected")
        update: FashionState = {
            "current_decision": decision,
            "interactions": state["interactions"] + [
                Interaction(sender="critic", recipient="shopper", event=event, product_id=product.id,
                            detail=None if decision.approved else decision.reason)
            ],
        }
        if decision.approved:
            update["cart"] = state["cart"] + [CartItem(product=product, size=state["size"],
                                                       appearance=proposal.appearance)]
            if final:
                update["last_rejection_reason"] = None
        else:
            update["last_rejection_reason"] = decision.reason
            if final:
                update["rejected_item_ids"] = state["rejected_item_ids"] | {product.id}
        return update

    def critic_judge(state: FashionState, session: ModelSession) -> FashionState:
        return judge(state, session, final=False)

    def critic_appeal(state: FashionState, session: ModelSession) -> FashionState:
        return judge(state, session, final=True)

    def shopper_appeal(state: FashionState, session: ModelSession) -> FashionState:
        proposal, decision = state["current_proposal"], state["current_decision"]
        assert proposal is not None and decision is not None
        product_id = proposal.product.id
        appeal = None
        if can_appeal(product_id, state["appealed_item_ids"]):
            appeal = shopper.consider_appeal(session, style_from(state), constraints_from(state),
                                             state["cart"], proposal, decision.reason)
        if not appeal:
            return {"rejected_item_ids": state["rejected_item_ids"] | {product_id}}
        if appeal.product_id != product_id:
            raise ValueError("An appeal must refer to the current proposal.")
        return {
            "current_appeal": appeal,
            "appealed_item_ids": state["appealed_item_ids"] | {product_id},
            "interactions": state["interactions"] + [
                Interaction(sender="shopper", recipient="critic", event="appeal",
                            product_id=product_id, detail=appeal.argument)
            ],
        }

    def sync_store_carts(state: FashionState) -> FashionState:
        return sync_carts(retailer_carts, state)

    def stop_check(state: FashionState) -> FashionState:
        elapsed = monotonic() - state["window_started_at"]
        reason = state["stop_reason"]
        if not missing_categories(state["categories"], state["cart"]):
            reason = "categories_filled"
        elif reason is None and state["proposed_count"] >= settings.max_proposals_per_trip:
            reason = "attempts_used"  # the user can ask to keep going; the cart and rejections are kept
        if reason is None:
            return {}
        return {"stop_reason": reason, "shopping_seconds": state["shopping_seconds"] + elapsed}

    def after_judge(state: FashionState) -> str:
        return "sync_store_carts" if state["current_decision"].approved else "shopper_appeal"

    graph = StateGraph(FashionState)
    graph.add_node("start_shopping", start_shopping)
    graph.add_node("stop_check", stop_check)
    graph.add_node("sync_store_carts", sync_store_carts)
    for node in (shopper_propose, critic_judge, shopper_appeal, critic_appeal):
        graph.add_node(node.__name__, with_model(model, settings, node))
    graph.add_edge(START, "start_shopping")
    graph.add_edge("start_shopping", "stop_check")
    graph.add_edge("sync_store_carts", "stop_check")
    graph.add_conditional_edges("critic_appeal", lambda state: "sync_store_carts" if
                                state["current_decision"].approved else "stop_check",
                                ["sync_store_carts", "stop_check"])
    graph.add_conditional_edges("stop_check", lambda state: END if state["stop_reason"] else "shopper_propose",
                                [END, "shopper_propose"])
    graph.add_conditional_edges("shopper_propose",
                                lambda state: "critic_judge" if state["current_proposal"] else "stop_check",
                                ["critic_judge", "stop_check"])
    graph.add_conditional_edges("critic_judge", after_judge, ["sync_store_carts", "shopper_appeal"])
    graph.add_conditional_edges("shopper_appeal",
                                lambda state: "critic_appeal" if state["current_appeal"] else "stop_check",
                                ["critic_appeal", "stop_check"])
    return graph.compile()
