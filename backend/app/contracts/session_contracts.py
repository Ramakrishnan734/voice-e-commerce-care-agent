"""Typed Redis SessionState contract owned exclusively by the LangGraph orchestrator."""

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.contracts.agent_contracts import (
    AuthContext,
    AuthMethod,
    AuthStage,
    ConversationContextSnapshot,
    ConversationTurn,
    DeliveryStatus,
    OTPChallengeSnapshot,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class OTPChallengeState(BaseModel):
    """Hashed ephemeral OTP challenge stored inside Redis SessionState (never plaintext OTP)."""

    pending_customer_id: Optional[int] = None
    pending_customer_name: Optional[str] = None
    pending_mobile_masked: Optional[str] = None
    mobile_hmac: Optional[str] = None
    otp_hash: str
    otp_salt: str
    is_decoy: bool = False
    expires_at: datetime
    sent_at: datetime
    verify_attempts: int = 0
    resend_count: int = 0

    def to_snapshot(self) -> OTPChallengeSnapshot:
        """Create a read-only `OTPChallengeSnapshot` for sub-agent execution."""
        return OTPChallengeSnapshot(**self.model_dump())


class SessionAuthState(BaseModel):
    """Authentication slice persisted inside Redis SessionState (no plaintext mobile/OTP)."""

    is_authenticated: bool = False
    auth_stage: AuthStage = "unauthenticated"
    auth_method: AuthMethod = "none"
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    mobile_number_masked: Optional[str] = None
    authenticated_at: Optional[datetime] = None
    auth_expires_at: Optional[datetime] = None
    failed_attempts: int = 0
    otp_challenge: Optional[OTPChallengeState] = None

    def is_valid_otp_session(self, now: Optional[datetime] = None) -> bool:
        """Return True strictly when session is OTP-verified and auth window has not expired."""
        if (
            not self.is_authenticated
            or self.auth_method != "otp_verified"
            or self.customer_id is None
        ):
            return False
        if self.auth_expires_at is None:
            return False
        current = now or _utc_now()
        return current < self.auth_expires_at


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
    state_version: int = Field(default=0, ge=0)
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

    def append_turn(
        self,
        user_text: str,
        assistant_text: str,
        max_messages: int = 10,
        *,
        assistant_delivery_status: DeliveryStatus = "completed",
        response_id: Optional[str] = None,
    ) -> None:
        """Append one user+assistant exchange and keep only the latest `max_messages`."""
        self.conversation_history.append(ConversationTurn(role="user", content=user_text))
        self.conversation_history.append(
            ConversationTurn(
                role="assistant",
                content=assistant_text,
                delivery_status=assistant_delivery_status,
                response_id=response_id,
            )
        )
        if max_messages > 0 and len(self.conversation_history) > max_messages:
            self.conversation_history = self.conversation_history[-max_messages:]
        self.turn_count += 1
        self.updated_at = _utc_now()

    def to_snapshot_meta(self) -> Any:
        """Project lightweight immutable metadata for optimistic CAS validation."""
        from app.services.streaming.protocol import SessionSnapshotMeta

        ch = self.auth.otp_challenge
        otp_ver = f"{ch.sent_at.isoformat()}:{ch.resend_count}" if ch is not None else None
        return SessionSnapshotMeta(
            status=self.status,
            state_version=self.state_version,
            auth_stage=self.auth.auth_stage,
            is_authenticated=self.auth.is_authenticated,
            turn_count=self.turn_count,
            otp_challenge_version=otp_ver,
        )

    def to_auth_context(self) -> AuthContext:
        """Project a read-only AuthContext snapshot for sub-agent execution."""
        return AuthContext(
            is_authenticated=self.auth.is_authenticated,
            auth_stage=self.auth.auth_stage,
            auth_method=self.auth.auth_method,
            customer_id=self.auth.customer_id,
            customer_name=self.auth.customer_name,
            mobile_number_masked=self.auth.mobile_number_masked,
            authenticated_at=self.auth.authenticated_at,
            auth_expires_at=self.auth.auth_expires_at,
            failed_attempts=self.auth.failed_attempts,
            otp_challenge=self.auth.otp_challenge.to_snapshot()
            if self.auth.otp_challenge is not None
            else None,
        )

    def to_conversation_snapshot(self) -> ConversationContextSnapshot:
        """Project a read-only ConversationContextSnapshot for sub-agent execution."""
        return ConversationContextSnapshot(
            last_order_id=self.context.last_order_id,
            last_ticket_id=self.context.last_ticket_id,
            last_refund_id=self.context.last_refund_id,
            recent_turns=list(self.conversation_history),
        )
