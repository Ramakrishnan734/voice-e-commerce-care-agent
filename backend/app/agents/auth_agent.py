"""Stateless Authentication sub-agent enforcing 2-step backend OTP verification.

Security invariants:
- Remains completely stateless (never imports or touches Redis).
- Strict anti-enumeration: valid 10-digit numbers always produce a uniform
  `otp_required` challenge (decoy hash if unregistered or unverified).
- Spoken OTPs are never accepted; verification runs exclusively via
  `verify_typed_otp()` from the dedicated backend REST endpoint.
- Uses CSPRNG 6-digit codes, per-challenge salts, keyed HMAC-SHA256 digests,
  and constant-time `hmac.compare_digest()`.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    AuthContext,
    AuthUpdate,
    BaseSubAgent,
    ContextUpdates,
    OTPChallengeSnapshot,
)
from app.core.logging import mask_mobile_number
from app.repositories.customer_repository import (
    CustomerRepository,
    normalize_mobile_number,
)
from app.services.otp import (
    MockOTPDeliveryService,
    OTPDeliveryError,
    OTPDeliveryService,
    generate_decoy_challenge_hash,
    generate_otp,
    generate_salt,
    hash_mobile_for_rate_limit,
    hash_otp,
    is_valid_otp_format,
    verify_otp_hash,
)

ANTI_ENUMERATION_OTP_PROMPT = (
    "If that mobile number is registered and verified, we've sent a 6-digit code. "
    "Please enter it on your screen to continue."
)
ANTI_ENUMERATION_RESEND_PROMPT = (
    "If that mobile number is registered and verified, we've sent a new 6-digit code. "
    "Please enter it on your screen to continue."
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AuthAgent(BaseSubAgent):
    """Stateless sub-agent issuing and verifying HMAC-hashed OTP challenges."""

    agent_name: str = "auth_agent"

    def __init__(
        self,
        repository: CustomerRepository,
        *,
        otp_delivery: Optional[OTPDeliveryService] = None,
        otp_secret_key: str = "dev-default-auth-agent-secret-key-000000",
        otp_length: int = 6,
        otp_ttl_seconds: int = 180,
        max_failed_attempts: int = 3,
        otp_resend_cooldown_seconds: int = 30,
        otp_max_resends: int = 2,
        session_auth_ttl_seconds: int = 900,
    ) -> None:
        self._repo = repository
        self._otp_delivery = otp_delivery or MockOTPDeliveryService()
        self._otp_secret_key = otp_secret_key
        self._otp_length = otp_length
        self._otp_ttl_seconds = otp_ttl_seconds
        self._max_failed_attempts = max_failed_attempts
        self._otp_resend_cooldown_seconds = otp_resend_cooldown_seconds
        self._otp_max_resends = otp_max_resends
        self._session_auth_ttl_seconds = session_auth_ttl_seconds

    @staticmethod
    def extract_mobile(request: AgentInput) -> Optional[str]:
        """Extract and normalize a 10-digit mobile number from entities or transcript."""
        from_entity = normalize_mobile_number(request.extracted_entities.mobile_number)
        if from_entity is not None:
            return from_entity
        return normalize_mobile_number(request.user_transcript)

    async def execute(
        self,
        request: AgentInput,
        *,
        now: Optional[datetime] = None,
    ) -> AgentOutput:
        """Initiate an OTP challenge from a spoken registered mobile number (never verifies OTP)."""
        current_time = now or _utc_now()

        if request.auth_context.is_otp_verified(current_time):
            name = request.auth_context.customer_name or "there"
            first_name = name.split()[0]
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="request_otp",
                status="success",
                customer_response=(
                    f"You're already verified, {first_name}. How can I help you today?"
                ),
                structured_data={
                    "customer_id": request.auth_context.customer_id,
                    "customer_name": request.auth_context.customer_name,
                    "mobile_number_masked": request.auth_context.mobile_number_masked,
                },
            )

        if (
            request.auth_context.auth_stage == "locked"
            or request.auth_context.failed_attempts >= self._max_failed_attempts
        ):
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="request_otp",
                status="business_rule_violation",
                customer_response=(
                    "Verification is locked for this call after too many failed attempts. "
                    "Please end the call and try again later."
                ),
                structured_data={
                    "failed_attempts": request.auth_context.failed_attempts,
                    "locked": True,
                },
                error=AgentError(
                    code="auth_locked",
                    message="Maximum authentication attempts exceeded for this session.",
                    retryable=False,
                ),
            )

        normalized_mobile = self.extract_mobile(request)
        if normalized_mobile is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="request_otp",
                status="needs_input",
                customer_response=(
                    "I didn't catch a valid 10-digit mobile number. "
                    "Could you please repeat your registered 10-digit mobile number?"
                ),
            )

        masked = mask_mobile_number(normalized_mobile)
        mobile_hmac = hash_mobile_for_rate_limit(normalized_mobile, self._otp_secret_key)
        customer = await self._repo.get_verified_by_mobile(normalized_mobile)
        expires_at = current_time + timedelta(seconds=self._otp_ttl_seconds)

        if customer is None:
            # Strict anti-enumeration: issue unmatchable decoy challenge, send no SMS.
            self._otp_delivery.clear_dev_otp(request.session_id)
            decoy_salt, decoy_hash = generate_decoy_challenge_hash(self._otp_secret_key)
            challenge = OTPChallengeSnapshot(
                pending_customer_id=None,
                pending_customer_name=None,
                pending_mobile_masked=masked,
                mobile_hmac=mobile_hmac,
                otp_hash=decoy_hash,
                otp_salt=decoy_salt,
                is_decoy=True,
                expires_at=expires_at,
                sent_at=current_time,
                verify_attempts=0,
                resend_count=0,
            )
        else:
            otp_code = generate_otp(self._otp_length)
            salt = generate_salt()
            otp_digest = hash_otp(
                otp_code,
                secret_key=self._otp_secret_key,
                session_id=request.session_id,
                customer_id=customer.id,
                salt=salt,
            )
            try:
                await self._otp_delivery.send_otp(
                    session_id=request.session_id,
                    mobile_number=customer.mobile_number,
                    otp_code=otp_code,
                    ttl_seconds=self._otp_ttl_seconds,
                )
            except OTPDeliveryError as exc:
                return AgentOutput(
                    agent_name=self.agent_name,
                    action_performed="request_otp",
                    status="error",
                    customer_response=(
                        "I'm unable to send a verification code right now. "
                        "Please try again in a moment."
                    ),
                    error=AgentError(
                        code=exc.code,
                        message=exc.message,
                        retryable=exc.retryable,
                    ),
                )

            challenge = OTPChallengeSnapshot(
                pending_customer_id=customer.id,
                pending_customer_name=customer.full_name,
                pending_mobile_masked=masked,
                mobile_hmac=mobile_hmac,
                otp_hash=otp_digest,
                otp_salt=salt,
                is_decoy=False,
                expires_at=expires_at,
                sent_at=current_time,
                verify_attempts=0,
                resend_count=0,
            )

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="request_otp",
            status="otp_required",
            customer_response=ANTI_ENUMERATION_OTP_PROMPT,
            structured_data={
                "otp_required": True,
                "otp_ttl_seconds": self._otp_ttl_seconds,
                "resend_cooldown_seconds": self._otp_resend_cooldown_seconds,
                "attempts_remaining": self._max_failed_attempts,
            },
            context_updates=ContextUpdates(
                auth_update=AuthUpdate(
                    is_authenticated=False,
                    auth_stage="otp_pending",
                    auth_method="none",
                    mobile_number_masked=masked,
                    failed_attempts=request.auth_context.failed_attempts,
                    otp_challenge=challenge,
                )
            ),
        )

    async def verify_typed_otp(
        self,
        *,
        session_id: str,
        otp_code: str,
        auth_context: AuthContext,
        now: Optional[datetime] = None,
    ) -> AgentOutput:
        """Verify a 6-digit OTP submitted exclusively via the typed keypad endpoint."""
        current_time = now or _utc_now()

        if auth_context.auth_stage == "locked":
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_otp",
                status="business_rule_violation",
                customer_response=(
                    "Verification is locked for this call after too many failed attempts. "
                    "Please end the call and try again later."
                ),
                structured_data={"locked": True},
                error=AgentError(
                    code="auth_locked",
                    message="Maximum verification attempts exceeded.",
                    retryable=False,
                ),
            )

        challenge = auth_context.otp_challenge
        if auth_context.auth_stage != "otp_pending" or challenge is None:
            if auth_context.is_otp_verified(current_time):
                return AgentOutput(
                    agent_name=self.agent_name,
                    action_performed="verify_otp",
                    status="business_rule_violation",
                    customer_response=(
                        "There is no active verification code pending. "
                        "Your account is already verified."
                    ),
                    structured_data={"already_verified": True},
                    error=AgentError(
                        code="no_active_otp",
                        message="OTP challenge already consumed or session already verified.",
                        retryable=False,
                    ),
                )
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_otp",
                status="needs_input",
                customer_response=(
                    "Please share your registered 10-digit mobile number first so I can send "
                    "a verification code."
                ),
                error=AgentError(
                    code="no_active_otp",
                    message="No active OTP challenge for this session.",
                    retryable=True,
                ),
            )

        if not is_valid_otp_format(otp_code, length=self._otp_length):
            remaining = max(0, self._max_failed_attempts - challenge.verify_attempts)
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_otp",
                status="otp_required",
                customer_response=f"Please enter a valid {self._otp_length}-digit verification code.",
                structured_data={
                    "otp_required": True,
                    "attempts_remaining": remaining,
                },
                error=AgentError(
                    code="invalid_otp_format",
                    message=f"OTP must be exactly {self._otp_length} digits.",
                    retryable=True,
                ),
            )

        if current_time >= challenge.expires_at:
            self._otp_delivery.clear_dev_otp(session_id)
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_otp",
                status="otp_required",
                customer_response=(
                    "Your verification code has expired. Please select Resend Code to get a new one."
                ),
                structured_data={
                    "otp_required": True,
                    "otp_expired": True,
                    "attempts_remaining": 0,
                },
                context_updates=ContextUpdates(
                    auth_update=AuthUpdate(
                        is_authenticated=False,
                        auth_stage="otp_pending",
                        auth_method="none",
                        mobile_number_masked=challenge.pending_mobile_masked,
                        failed_attempts=auth_context.failed_attempts,
                        otp_challenge=challenge.model_copy(
                            update={"otp_hash": "", "otp_salt": ""}
                        ),
                    )
                ),
                error=AgentError(
                    code="otp_expired",
                    message="The OTP has expired.",
                    retryable=True,
                ),
            )

        if challenge.verify_attempts >= self._max_failed_attempts:
            self._otp_delivery.clear_dev_otp(session_id)
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_otp",
                status="business_rule_violation",
                customer_response=(
                    "You have reached the maximum number of verification attempts for this call. "
                    "Please end the call and try again later."
                ),
                structured_data={"locked": True},
                context_updates=ContextUpdates(
                    auth_update=AuthUpdate(
                        is_authenticated=False,
                        auth_stage="locked",
                        auth_method="none",
                        failed_attempts=self._max_failed_attempts,
                        clear_otp_challenge=True,
                    )
                ),
                error=AgentError(
                    code="auth_locked",
                    message="Maximum OTP verification attempts exceeded.",
                    retryable=False,
                ),
            )

        digest_ok = verify_otp_hash(
            otp_code,
            expected_hash=challenge.otp_hash,
            secret_key=self._otp_secret_key,
            session_id=session_id,
            customer_id=(
                challenge.pending_customer_id
                if challenge.pending_customer_id is not None
                else 0
            ),
            salt=challenge.otp_salt,
            length=self._otp_length,
        )
        matched = bool(
            not challenge.is_decoy
            and challenge.pending_customer_id is not None
            and digest_ok
        )

        if not matched:
            new_attempts = challenge.verify_attempts + 1
            remaining = max(0, self._max_failed_attempts - new_attempts)
            locked = new_attempts >= self._max_failed_attempts

            if locked:
                self._otp_delivery.clear_dev_otp(session_id)
                return AgentOutput(
                    agent_name=self.agent_name,
                    action_performed="verify_otp",
                    status="business_rule_violation",
                    customer_response=(
                        "That verification code is invalid. You have reached the maximum number "
                        "of attempts for this call. Please end the call and try again later."
                    ),
                    structured_data={"locked": True, "attempts_remaining": 0},
                    context_updates=ContextUpdates(
                        auth_update=AuthUpdate(
                            is_authenticated=False,
                            auth_stage="locked",
                            auth_method="none",
                            mobile_number_masked=challenge.pending_mobile_masked,
                            failed_attempts=new_attempts,
                            clear_otp_challenge=True,
                        )
                    ),
                    error=AgentError(
                        code="auth_locked",
                        message="Maximum OTP verification attempts exceeded.",
                        retryable=False,
                    ),
                )

            attempt_word = "attempt" if remaining == 1 else "attempts"
            updated_challenge = challenge.model_copy(update={"verify_attempts": new_attempts})
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="verify_otp",
                status="otp_required",
                customer_response=(
                    f"That verification code is invalid. You have {remaining} {attempt_word} "
                    "remaining. Please check the code and try again."
                ),
                structured_data={
                    "otp_required": True,
                    "attempts_remaining": remaining,
                },
                context_updates=ContextUpdates(
                    auth_update=AuthUpdate(
                        is_authenticated=False,
                        auth_stage="otp_pending",
                        auth_method="none",
                        mobile_number_masked=challenge.pending_mobile_masked,
                        failed_attempts=new_attempts,
                        otp_challenge=updated_challenge,
                    )
                ),
                error=AgentError(
                    code="invalid_otp",
                    message="Invalid verification code.",
                    retryable=True,
                ),
            )

        # Success: immediately consume OTP (single-use) and issue OTP-verified auth window.
        assert challenge.pending_customer_id is not None
        self._otp_delivery.clear_dev_otp(session_id)
        customer_name = challenge.pending_customer_name or "Customer"
        first_name = customer_name.split()[0]
        auth_expires_at = current_time + timedelta(seconds=self._session_auth_ttl_seconds)

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="verify_otp",
            status="success",
            customer_response=f"Thank you, {first_name}. Your account is verified.",
            structured_data={
                "customer_id": challenge.pending_customer_id,
                "customer_name": customer_name,
                "mobile_number_masked": challenge.pending_mobile_masked,
                "auth_method": "otp_verified",
            },
            context_updates=ContextUpdates(
                auth_update=AuthUpdate(
                    is_authenticated=True,
                    auth_stage="verified",
                    auth_method="otp_verified",
                    customer_id=challenge.pending_customer_id,
                    customer_name=customer_name,
                    mobile_number_masked=challenge.pending_mobile_masked,
                    authenticated_at=current_time,
                    auth_expires_at=auth_expires_at,
                    failed_attempts=0,
                    clear_otp_challenge=True,
                )
            ),
        )

    async def resend_otp(
        self,
        *,
        session_id: str,
        auth_context: AuthContext,
        now: Optional[datetime] = None,
    ) -> AgentOutput:
        """Rotate and resend an OTP challenge while enforcing cooldown and max resend limits."""
        current_time = now or _utc_now()

        if auth_context.auth_stage == "locked":
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="resend_otp",
                status="business_rule_violation",
                customer_response=(
                    "Verification is locked for this call after too many failed attempts."
                ),
                structured_data={"locked": True},
                error=AgentError(
                    code="auth_locked",
                    message="Session authentication locked.",
                    retryable=False,
                ),
            )

        challenge = auth_context.otp_challenge
        if auth_context.auth_stage != "otp_pending" or challenge is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="resend_otp",
                status="needs_input",
                customer_response=(
                    "Please share your registered 10-digit mobile number first to request a code."
                ),
                error=AgentError(
                    code="otp_not_requested",
                    message="No active OTP challenge to resend.",
                    retryable=True,
                ),
            )

        elapsed = (current_time - challenge.sent_at).total_seconds()
        if elapsed < self._otp_resend_cooldown_seconds:
            wait_seconds = max(1, int(self._otp_resend_cooldown_seconds - elapsed + 0.999))
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="resend_otp",
                status="otp_required",
                customer_response=(
                    f"Please wait {wait_seconds} seconds before requesting a new verification code."
                ),
                structured_data={
                    "otp_required": True,
                    "cooldown_remaining_seconds": wait_seconds,
                    "attempts_remaining": max(0, self._max_failed_attempts - challenge.verify_attempts),
                },
                error=AgentError(
                    code="otp_resend_cooldown",
                    message=f"Resend cooldown active ({wait_seconds}s remaining).",
                    retryable=True,
                ),
            )

        if challenge.resend_count >= self._otp_max_resends:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="resend_otp",
                status="business_rule_violation",
                customer_response=(
                    "You have reached the maximum number of code resend requests for this call. "
                    "Please end the call and try again later."
                ),
                structured_data={"otp_required": True, "max_resends_reached": True},
                error=AgentError(
                    code="otp_max_resends",
                    message="Maximum OTP resend requests exceeded.",
                    retryable=False,
                ),
            )

        expires_at = current_time + timedelta(seconds=self._otp_ttl_seconds)
        new_resend_count = challenge.resend_count + 1

        if challenge.is_decoy or challenge.pending_customer_id is None:
            self._otp_delivery.clear_dev_otp(session_id)
            decoy_salt, decoy_hash = generate_decoy_challenge_hash(self._otp_secret_key)
            rotated = challenge.model_copy(
                update={
                    "otp_hash": decoy_hash,
                    "otp_salt": decoy_salt,
                    "expires_at": expires_at,
                    "sent_at": current_time,
                    "verify_attempts": 0,
                    "resend_count": new_resend_count,
                }
            )
        else:
            customer = await self._repo.get_by_id(challenge.pending_customer_id)
            if customer is None or not customer.is_phone_verified:
                self._otp_delivery.clear_dev_otp(session_id)
                decoy_salt, decoy_hash = generate_decoy_challenge_hash(self._otp_secret_key)
                rotated = challenge.model_copy(
                    update={
                        "pending_customer_id": None,
                        "is_decoy": True,
                        "otp_hash": decoy_hash,
                        "otp_salt": decoy_salt,
                        "expires_at": expires_at,
                        "sent_at": current_time,
                        "verify_attempts": 0,
                        "resend_count": new_resend_count,
                    }
                )
            else:
                otp_code = generate_otp(self._otp_length)
                salt = generate_salt()
                otp_digest = hash_otp(
                    otp_code,
                    secret_key=self._otp_secret_key,
                    session_id=session_id,
                    customer_id=customer.id,
                    salt=salt,
                )
                try:
                    await self._otp_delivery.send_otp(
                        session_id=session_id,
                        mobile_number=customer.mobile_number,
                        otp_code=otp_code,
                        ttl_seconds=self._otp_ttl_seconds,
                    )
                except OTPDeliveryError as exc:
                    return AgentOutput(
                        agent_name=self.agent_name,
                        action_performed="resend_otp",
                        status="error",
                        customer_response=(
                            "I'm unable to resend the verification code right now. "
                            "Please try again in a moment."
                        ),
                        error=AgentError(
                            code=exc.code,
                            message=exc.message,
                            retryable=exc.retryable,
                        ),
                    )
                rotated = challenge.model_copy(
                    update={
                        "otp_hash": otp_digest,
                        "otp_salt": salt,
                        "expires_at": expires_at,
                        "sent_at": current_time,
                        "verify_attempts": 0,
                        "resend_count": new_resend_count,
                    }
                )

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="resend_otp",
            status="otp_required",
            customer_response=ANTI_ENUMERATION_RESEND_PROMPT,
            structured_data={
                "otp_required": True,
                "otp_ttl_seconds": self._otp_ttl_seconds,
                "resend_cooldown_seconds": self._otp_resend_cooldown_seconds,
                "attempts_remaining": self._max_failed_attempts,
                "resends_remaining": max(0, self._otp_max_resends - new_resend_count),
            },
            context_updates=ContextUpdates(
                auth_update=AuthUpdate(
                    is_authenticated=False,
                    auth_stage="otp_pending",
                    auth_method="none",
                    mobile_number_masked=challenge.pending_mobile_masked,
                    failed_attempts=0,
                    otp_challenge=rotated,
                )
            ),
        )
