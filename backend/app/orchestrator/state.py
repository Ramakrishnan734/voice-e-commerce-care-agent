"""State models for the LangGraph orchestrator."""

from typing import Any, Optional, TypedDict

from pydantic import BaseModel, Field

from app.contracts.agent_contracts import AgentError, AgentOutput
from app.contracts.session_contracts import SessionState
from app.orchestrator.intent_classifier import IntentClassification


class OrchestratorResult(BaseModel):
    """Normalized turn result returned by `OrchestratorGraph.run_turn()`."""

    session_id: str
    response_text: str
    intent: str
    sub_action: Optional[str] = None
    agent_name: str
    status: str
    session_ended: bool = False
    structured_data: dict[str, Any] = Field(default_factory=dict)
    latency_ms: dict[str, float] = Field(default_factory=dict)
    error: Optional[AgentError] = None


class OrchestratorGraphState(TypedDict, total=False):
    """Mutable LangGraph state passed between orchestrator nodes during one turn."""

    session_id: str
    user_transcript: str
    session_state: SessionState
    classification: IntentClassification
    route: str
    resumed_from_auth: bool
    auth_prefix: str
    agent_output: AgentOutput
    response_text: str
    intent: str
    sub_action: Optional[str]
    agent_name: str
    status: str
    session_ended: bool
    structured_data: dict[str, Any]
    error: Optional[AgentError]
    stage_latencies: dict[str, float]
