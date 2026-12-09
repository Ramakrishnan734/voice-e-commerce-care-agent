"""Stateless Authentication sub-agent (registered mobile number verification, no OTP).

Deliberate MVP scope limitation (Gap 2): authenticates callers using their spoken
registered 10-digit mobile number without SMS OTP, guarded by a per-session failed
attempt lockout (`max_failed_attempts=3`) and automatic log masking.
"""

from typing import Optional

from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    AuthUpdate,
    BaseSubAgent,
    ContextUpdates,
)
from app.core.logging import mask_mobile_number
from app.repositories.customer_repository import (
    CustomerRepository,
    normalize_mobile_number,
)


class AuthAgent(BaseSubAgent):
    """Stateless sub-agent verifying customer identity against PostgreSQL `customers`."""

    agent_name: str = "auth_agent"

    def __init__(
        self,
        repository: CustomerRepository,
        max_failed_attempts: int = 3,
    ) -> None:
        self._repo = repository
        self._max_failed_attempts = max_failed_attempts

    @staticmethod
    def _extract_mobile(request: AgentInput) -> Optional[str]:
        from_entity = normalize_mobile_number(request.extracted_entities.mobile_number)
        if from_entity is not None:
            return from_entity
        return normalize_mobile_number(request.user_transcript)

    async def execute(self, request: AgentInput) -> AgentOutput:
        """Verify customer mobile number, enforce attempt limits, and return AuthUpdate."""
        if request.auth_context.is_authenticated:
            name = request.auth_context.customer_name or "there"
            first_name = name.split()[0]
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_mobile",
                status="success",
                customer_response=(
                    f"You're already verified, {first_name}. How can I help you today?"
                ),
                structured_data={
                    "customer_id": request.auth_context.customer_id,
                    "customer_name": request.auth_context.customer_name,
                },
            )

        current_failures = request.auth_context.failed_attempts
        if current_failures >= self._max_failed_attempts:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_mobile",
                status="business_rule_violation",
                customer_response=(
                    "You have reached the maximum number of verification attempts for this call. "
                    "Please end the call and try again with your registered mobile number."
                ),
                structured_data={"failed_attempts": current_failures, "locked": True},
                error=AgentError(
                    code="auth_locked",
                    message="Maximum authentication attempts exceeded for this session.",
                    retryable=False,
                ),
            )

        normalized_mobile = self._extract_mobile(request)
        if normalized_mobile is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_mobile",
                status="needs_input",
                customer_response=(
                    "I didn't catch a valid 10-digit mobile number. "
                    "Could you please repeat your registered mobile number?"
                ),
            )

        customer = await self._repo.get_by_mobile(normalized_mobile)
        masked = mask_mobile_number(normalized_mobile)

        if customer is None:
            new_failures = current_failures + 1
            remaining = max(0, self._max_failed_attempts - new_failures)
            locked = new_failures >= self._max_failed_attempts
            if locked:
                reply = (
                    f"I couldn't find an account matching mobile number ending in {normalized_mobile[-4:]}. "
                    "You have reached the maximum number of verification attempts for this call."
                )
            else:
                attempt_word = "attempt" if remaining == 1 else "attempts"
                reply = (
                    f"I couldn't find an account registered with mobile number ending in "
                    f"{normalized_mobile[-4:]}. You have {remaining} {attempt_word} remaining. "
                    "Please share your registered 10-digit mobile number."
                )

            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_mobile",
                status="business_rule_violation" if locked else "not_found",
                customer_response=reply,
                structured_data={
                    "mobile_number_masked": masked,
                    "failed_attempts": new_failures,
                    "locked": locked,
                },
                context_updates=ContextUpdates(
                    auth_update=AuthUpdate(
                        is_authenticated=False,
                        failed_attempts=new_failures,
                    )
                ),
                error=AgentError(
                    code="auth_locked" if locked else "customer_not_found",
                    message="Mobile number not registered.",
                    retryable=not locked,
                ),
            )

        first_name = customer.full_name.split()[0]
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="verify_mobile",
            status="success",
            customer_response=f"Thank you, {first_name}. Your account is verified.",
            structured_data={
                "customer_id": customer.id,
                "customer_code": customer.customer_code,
                "customer_name": customer.full_name,
                "mobile_number_masked": masked,
            },
            context_updates=ContextUpdates(
                auth_update=AuthUpdate(
                    is_authenticated=True,
                    customer_id=customer.id,
                    customer_name=customer.full_name,
                    mobile_number=customer.mobile_number,
                    mobile_number_masked=masked,
                    failed_attempts=0,
                )
            ),
        )
