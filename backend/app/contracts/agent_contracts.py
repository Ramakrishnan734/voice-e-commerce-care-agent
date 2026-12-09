"""Standardized Pydantic v2 I/O contracts and ABC for all stateless sub-agents."""

from abc import ABC, abstractmethod
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class ExtractedEntities(BaseModel):
    """Structured entities extracted by the LLM orchestrator from user speech."""

    order_id: Optional[str] = None
    mobile_number: Optional[str] = None
    issue_type: Optional[str] = None
    description: Optional[str] = None
    refund_id: Optional[str] = None
    ticket_id: Optional[str] = None


class AuthContext(BaseModel):
    """Read-only authentication snapshot passed from orchestrator to sub-agents."""

    is_authenticated: bool = False
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    failed_attempts: int = 0


class ConversationTurn(BaseModel):
    """Single message turn in the rolling conversation window."""

    role: Literal["user", "assistant"]
    content: str


class ConversationContextSnapshot(BaseModel):
    """Read-only conversational reference snapshot passed to sub-agents."""

    last_order_id: Optional[str] = None
    last_ticket_id: Optional[str] = None
    last_refund_id: Optional[str] = None
    recent_turns: list[ConversationTurn] = Field(default_factory=list)


class AuthUpdate(BaseModel):
    """Authentication state update requested by AuthAgent for orchestrator persistence."""

    is_authenticated: bool
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    mobile_number: Optional[str] = None
    mobile_number_masked: Optional[str] = None
    failed_attempts: int = 0


class ContextUpdates(BaseModel):
    """Entity/auth updates returned by a sub-agent to the single-writer orchestrator."""

    last_order_id: Optional[str] = None
    last_ticket_id: Optional[str] = None
    last_refund_id: Optional[str] = None
    auth_update: Optional[AuthUpdate] = None


class AgentError(BaseModel):
    """Structured error metadata when a sub-agent encounters a failure."""

    code: str
    message: str
    retryable: bool = False


class AgentInput(BaseModel):
    """Immutable input contract passed by the orchestrator to any sub-agent."""

    session_id: str
    turn_id: int = Field(ge=0)
    user_transcript: str
    intent: Literal["auth", "order", "complaint", "refund"]
    sub_action: str
    extracted_entities: ExtractedEntities = Field(default_factory=ExtractedEntities)
    auth_context: AuthContext = Field(default_factory=AuthContext)
    conversation_context: ConversationContextSnapshot = Field(
        default_factory=ConversationContextSnapshot
    )


class AgentOutput(BaseModel):
    """Standardized output contract returned by every stateless sub-agent."""

    agent_name: str
    action_performed: str
    status: Literal[
        "success",
        "needs_input",
        "requires_auth",
        "not_found",
        "business_rule_violation",
        "error",
    ]
    customer_response: str
    structured_data: dict[str, Any] = Field(default_factory=dict)
    context_updates: ContextUpdates = Field(default_factory=ContextUpdates)
    error: Optional[AgentError] = None


class BaseSubAgent(ABC):
    """Abstract base class implemented by Auth, Order, Complaint, and Refund agents."""

    agent_name: str = "base"

    @abstractmethod
    async def execute(self, request: AgentInput) -> AgentOutput:
        """Execute the sub-agent workflow deterministically without touching Redis."""
