"""Compiled LangGraph state machine for the Voice E-commerce Orchestrator."""

import time
from typing import Optional

from langgraph.graph import END, START, StateGraph

from app.contracts.agent_contracts import BaseSubAgent
from app.core.config import Settings
from app.orchestrator.intent_classifier import IntentClassifier
from app.orchestrator.nodes import OrchestratorNodes, UnimplementedSubAgent
from app.orchestrator.state import OrchestratorGraphState, OrchestratorResult
from app.services.session_store import RedisSessionStore


class OrchestratorGraph:
    """Compiles and executes the LangGraph orchestrator topology."""

    def __init__(
        self,
        *,
        session_store: RedisSessionStore,
        classifier: IntentClassifier,
        settings: Settings,
        agents: Optional[dict[str, BaseSubAgent]] = None,
    ) -> None:
        self._agents: dict[str, BaseSubAgent] = {
            "auth": UnimplementedSubAgent("auth_agent"),
            "order": UnimplementedSubAgent("order_agent"),
            "complaint": UnimplementedSubAgent("complaint_agent"),
            "refund": UnimplementedSubAgent("refund_agent"),
        }
        if agents:
            self._agents.update(agents)

        self._nodes = OrchestratorNodes(
            session_store=session_store,
            classifier=classifier,
            settings=settings,
            agents=self._agents,
        )
        self._graph = self._compile_graph()

    def register_agent(self, intent: str, agent: BaseSubAgent) -> None:
        """Register or replace a stateless sub-agent implementation at startup."""
        self._agents[intent] = agent

    def _compile_graph(self):
        graph = StateGraph(OrchestratorGraphState)

        graph.add_node("load_session", self._nodes.load_session_node)
        graph.add_node("classify_intent", self._nodes.classify_intent_node)
        graph.add_node("auth_required", self._nodes.auth_required_node)
        graph.add_node("auth_agent", self._nodes.auth_agent_node)
        graph.add_node("order_agent", self._nodes.order_agent_node)
        graph.add_node("complaint_agent", self._nodes.complaint_agent_node)
        graph.add_node("refund_agent", self._nodes.refund_agent_node)
        graph.add_node("fallback", self._nodes.fallback_node)
        graph.add_node("goodbye", self._nodes.goodbye_node)
        graph.add_node("persist_session", self._nodes.persist_session_node)

        graph.add_edge(START, "load_session")
        graph.add_edge("load_session", "classify_intent")

        graph.add_conditional_edges(
            "classify_intent",
            self._nodes.route_after_classification,
            {
                "auth_required": "auth_required",
                "auth": "auth_agent",
                "order": "order_agent",
                "complaint": "complaint_agent",
                "refund": "refund_agent",
                "fallback": "fallback",
                "goodbye": "goodbye",
            },
        )

        graph.add_conditional_edges(
            "auth_agent",
            self._nodes.route_after_auth,
            {
                "order": "order_agent",
                "complaint": "complaint_agent",
                "refund": "refund_agent",
                "persist": "persist_session",
            },
        )

        graph.add_edge("auth_required", "persist_session")
        graph.add_edge("order_agent", "persist_session")
        graph.add_edge("complaint_agent", "persist_session")
        graph.add_edge("refund_agent", "persist_session")
        graph.add_edge("fallback", "persist_session")
        graph.add_edge("goodbye", "persist_session")
        graph.add_edge("persist_session", END)

        return graph.compile()

    async def run_turn(self, session_id: str, transcript: str) -> OrchestratorResult:
        """Execute one conversational turn for an active session."""
        started = time.perf_counter()
        final_state = await self._graph.ainvoke(
            {
                "session_id": session_id,
                "user_transcript": transcript,
            }
        )
        latencies = dict(final_state.get("stage_latencies") or {})
        latencies["orchestrator_total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)

        return OrchestratorResult(
            session_id=session_id,
            response_text=final_state["response_text"],
            intent=final_state["intent"],
            sub_action=final_state.get("sub_action"),
            agent_name=final_state["agent_name"],
            status=final_state["status"],
            session_ended=bool(final_state.get("session_ended", False)),
            structured_data=dict(final_state.get("structured_data") or {}),
            latency_ms=latencies,
            error=final_state.get("error"),
        )
