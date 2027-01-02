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


class StreamingTurnOutcome(BaseModel):
    """Outcome of `OrchestratorGraph.run_streaming_turn_commit()` for Phase 3 streaming."""

    committed: bool
    result: Optional[OrchestratorResult] = None
    route: str = ""
    action_performed: Optional[str] = None
    resumed_from_auth: bool = False
    state_version: Optional[int] = None
    is_authenticated: bool = False
    superseded_reason: Optional[str] = None
    history_pre_stamped: bool = False
    latency_ms: dict[str, float] = Field(default_factory=dict)


class OrchestratorGraphState(TypedDict, total=False):
    """Mutable LangGraph state passed between orchestrator nodes during one turn."""

    session_id: str
    user_transcript: str
    session_state: SessionState
    loaded_state_version: int
    classification: IntentClassification
    route: str
    resumed_from_auth: bool
    auth_prefix: str
    agent_output: AgentOutput
    response_id: Optional[str]
    response_text: str
    history_assistant_text: str
    assistant_delivery_status: str
    intent: str
    sub_action: Optional[str]
    action_performed: Optional[str]
    agent_name: str
    status: str
    session_ended: bool
    structured_data: dict[str, Any]
    error: Optional[AgentError]
    stage_latencies: dict[str, float]
