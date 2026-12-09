"""Typed Redis SessionState contract owned exclusively by the LangGraph orchestrator."""

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.contracts.agent_contracts import (
    AuthContext,
    ConversationContextSnapshot,
    ConversationTurn,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SessionAuthState(BaseModel):
    """Authentication slice persisted inside Redis SessionState."""

    is_authenticated: bool = False
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    mobile_number: Optional[str] = None
    mobile_number_masked: Optional[str] = None
    failed_attempts: int = 0


class SessionContextState(BaseModel):
    """Active conversational entities and pending-intent state inside Redis."""

    active_intent: Optional[str] = None
    active_action: Optional[str] = None
    last_order_id: Optional[str] = None
    mentioned_order_ids: list[str] = Field(default_factory=list)
    last_ticket_id: Optional[str] = None
    last_refund_id: Optional[str] = None
    pending_intent: Optional[str] = None
    pending_sub_action: Optional[str] = None
    pending_user_utterance: Optional[str] = None
    pending_entities: Optional[dict[str, Any]] = None
    clarification_count: int = 0


class SessionState(BaseModel):
    """Canonical per-call state stored in Redis under `session:{session_id}`."""

    session_id: str
    status: Literal["active", "ended"] = "active"
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    turn_count: int = 0
    auth: SessionAuthState = Field(default_factory=SessionAuthState)
    context: SessionContextState = Field(default_factory=SessionContextState)
    last_agent_result: Optional[dict[str, Any]] = None
    conversation_history: list[ConversationTurn] = Field(default_factory=list)

    def record_order_id(self, order_id: str) -> None:
        """Record an order ID as active and append it to mentioned_order_ids."""
        self.context.last_order_id = order_id
        if order_id not in self.context.mentioned_order_ids:
            self.context.mentioned_order_ids.append(order_id)

    def append_turn(self, user_text: str, assistant_text: str, max_messages: int = 10) -> None:
        """Append one user+assistant exchange and keep only the latest `max_messages`."""
        self.conversation_history.append(ConversationTurn(role="user", content=user_text))
        self.conversation_history.append(ConversationTurn(role="assistant", content=assistant_text))
        if max_messages > 0 and len(self.conversation_history) > max_messages:
            self.conversation_history = self.conversation_history[-max_messages:]
        self.turn_count += 1
        self.updated_at = _utc_now()

    def to_auth_context(self) -> AuthContext:
        """Project a read-only AuthContext snapshot for sub-agent execution."""
        return AuthContext(
            is_authenticated=self.auth.is_authenticated,
            customer_id=self.auth.customer_id,
            customer_name=self.auth.customer_name,
            failed_attempts=self.auth.failed_attempts,
        )

    def to_conversation_snapshot(self) -> ConversationContextSnapshot:
        """Project a read-only ConversationContextSnapshot for sub-agent execution."""
        return ConversationContextSnapshot(
            last_order_id=self.context.last_order_id,
            last_ticket_id=self.context.last_ticket_id,
            last_refund_id=self.context.last_refund_id,
            recent_turns=list(self.conversation_history),
        )
