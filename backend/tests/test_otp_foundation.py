"""Unit and Redis/Postgres integration tests for Milestone 15: OTP Auth Foundation."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from app.contracts.session_contracts import OTPChallengeState, SessionAuthState, SessionState
from app.core.config import Settings
from app.core.logging import JsonFormatter, sanitize_log_payload, sanitize_log_text
from app.db.models import Customer
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.repositories.customer_repository import CustomerRepository
from app.services.otp import (
    MockOTPDeliveryService,
    OTPDeliveryError,
    TwilioSMSOTPDeliveryService,
    create_otp_delivery_service,
    generate_decoy_challenge_hash,
    generate_otp,
    generate_salt,
    hash_mobile_for_rate_limit,
    hash_otp,
    is_valid_otp_format,
    verify_otp_hash,
)
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore, SessionLockTimeoutError


def test_otp_generation_preserves_format_and_hmac_verification() -> None:
    secret = "s" * 40
    samples = [generate_otp(6) for _ in range(60)]
    assert all(is_valid_otp_format(code, length=6) for code in samples)
    assert len(set(samples)) > 50  # CSPRNG entropy check

    # Explicitly test leading zeros
    otp = "004912"
    assert is_valid_otp_format(otp, length=6) is True
    assert is_valid_otp_format("00491", length=6) is False
    assert is_valid_otp_format("00491a", length=6) is False

    salt = generate_salt()
    digest = hash_otp(otp, secret_key=secret, session_id="sess-1", customer_id=7, salt=salt)
    assert otp not in digest
    assert verify_otp_hash(
        "004912",
        expected_hash=digest,
        secret_key=secret,
        session_id="sess-1",
        customer_id=7,
        salt=salt,
    )
    assert not verify_otp_hash(
        "004913",
        expected_hash=digest,
        secret_key=secret,
        session_id="sess-1",
        customer_id=7,
        salt=salt,
    )
    # Session & customer domain separation
    assert not verify_otp_hash(
        "004912",
        expected_hash=digest,
        secret_key=secret,
        session_id="sess-2",
        customer_id=7,
        salt=salt,
    )
    assert not verify_otp_hash(
        "004912",
        expected_hash=digest,
        secret_key=secret,
        session_id="sess-1",
        customer_id=8,
        salt=salt,
    )

    # Decoy challenge never matches
    decoy_salt, decoy_hash = generate_decoy_challenge_hash(secret)
    assert not verify_otp_hash(
        "004912",
        expected_hash=decoy_hash,
        secret_key=secret,
        session_id="sess-1",
        customer_id=0,
        salt=decoy_salt,
    )


def test_production_security_config_blocks_mock_otp_and_weak_secret() -> None:
    prod_mock = Settings(
        app_env="production",
        otp_delivery_provider="mock",
        otp_secret_key="x" * 40,
    )
    assert prod_mock.is_dev_mock_otp_allowed is False
    with pytest.raises(RuntimeError, match="forbidden in production"):
        create_otp_delivery_service(prod_mock)

    prod_weak_secret = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="short",
    )
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        prod_weak_secret.validate_security_config()

    prod_placeholder_secret = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="change_me_to_a_32_plus_char_random_secret",
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+15005550006",
    )
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        prod_placeholder_secret.validate_security_config()

    prod_missing_twilio = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="z" * 40,
        twilio_account_sid="AC123",
        twilio_auth_token="",
        twilio_from_number=None,
    )
    with pytest.raises(RuntimeError, match="TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER"):
        prod_missing_twilio.validate_security_config()

    prod_valid = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="z" * 40,
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+15005550006",
    )
    svc = create_otp_delivery_service(prod_valid)
    assert isinstance(svc, TwilioSMSOTPDeliveryService)
    assert svc.get_dev_otp("any-session") is None


@pytest.mark.asyncio
async def test_mock_otp_delivery_does_not_log_otp_or_phone(caplog) -> None:
    svc = MockOTPDeliveryService()
    with caplog.at_level(logging.INFO, logger="app.services.otp.mock_delivery"):
        await svc.send_otp(
            session_id="sess-dev-1",
            mobile_number="9876543210",
            otp_code="019283",
            ttl_seconds=180,
        )

    assert svc.get_dev_otp("sess-dev-1") == "019283"
    svc.clear_dev_otp("sess-dev-1")
    assert svc.get_dev_otp("sess-dev-1") is None

    formatter = JsonFormatter()
    rendered = "\n".join(formatter.format(rec) for rec in caplog.records)
    assert "019283" not in rendered
    assert "9876543210" not in rendered
    assert "******3210" in rendered


@pytest.mark.asyncio
async def test_twilio_otp_delivery_request_and_error_handling(caplog) -> None:
    captured: dict[str, str] = {}

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(201, json={"sid": "SM123"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        svc = TwilioSMSOTPDeliveryService(
            account_sid="AC999",
            auth_token="secret-auth-token",
            from_number="+15005550006",
            http_client=client,
        )
        with caplog.at_level(logging.INFO, logger="app.services.otp.twilio_delivery"):
            await svc.send_otp(
                session_id="sess-prod-1",
                mobile_number="9876543210",
                otp_code="045678",
                ttl_seconds=180,
            )

    assert captured["url"].endswith("/Accounts/AC999/Messages.json")
    assert "To=%2B919876543210" in captured["body"]
    assert "045678" in captured["body"]
    formatter = JsonFormatter()
    rendered = "\n".join(formatter.format(rec) for rec in caplog.records)
    assert "045678" not in rendered
    assert "9876543210" not in rendered
    assert "secret-auth-token" not in rendered

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(503, text="down"))
    ) as client:
        svc = TwilioSMSOTPDeliveryService(
            account_sid="AC999",
            auth_token="tok",
            from_number="+15005550006",
            http_client=client,
        )
        with pytest.raises(OTPDeliveryError) as exc:
            await svc.send_otp(
                session_id="sess-prod-2",
                mobile_number="9876543210",
                otp_code="112233",
                ttl_seconds=180,
            )
        assert exc.value.code == "otp_provider_rejected"
        assert exc.value.retryable is True


def test_log_sanitizer_redacts_otp_keys_and_inline_codes_but_preserves_order_ids() -> None:
    sanitized = sanitize_log_payload(
        {
            "otp": "012345",
            "otp_code": "012345",
            "otp_hash": "abcdef",
            "otp_salt": "salt123",
            "twilio_auth_token": "tok999",
            "mobile_number": "9876543210",
            "order_id": "ORD-1002",
        }
    )
    assert sanitized["otp"] == "[REDACTED]"
    assert sanitized["otp_code"] == "[REDACTED]"
    assert sanitized["otp_hash"] == "[REDACTED]"
    assert sanitized["otp_salt"] == "[REDACTED]"
    assert sanitized["twilio_auth_token"] == "[REDACTED]"
    assert sanitized["mobile_number"] == "******3210"
    assert sanitized["order_id"] == "ORD-1002"

    text_clean = sanitize_log_text("Order ORD-1002 verification code is 045678 for 9876543210")
    assert "ORD-1002" in text_clean
    assert "045678" not in text_clean
    assert "9876543210" not in text_clean
    assert "[REDACTED_OTP]" in text_clean


def test_session_auth_state_enforces_otp_method_expiry_and_no_plaintext_mobile() -> None:
    now = datetime.now(timezone.utc)
    challenge = OTPChallengeState(
        pending_customer_id=1,
        pending_customer_name="Aarav Sharma",
        pending_mobile_masked="******3210",
        mobile_hmac="hmac_val",
        otp_hash="hashed_val",
        otp_salt="salt_val",
        expires_at=now + timedelta(minutes=3),
        sent_at=now,
    )
    state = SessionState(
        session_id="sess-auth-check",
        auth=SessionAuthState(
            is_authenticated=False,
            auth_stage="otp_pending",
            auth_method="none",
            mobile_number_masked="******3210",
            otp_challenge=challenge,
        ),
    )
    dumped = json.loads(state.model_dump_json())
    assert "mobile_number" not in dumped["auth"]
    assert state.auth.is_valid_otp_session(now) is False

    # Bare is_authenticated=True without otp_verified is NOT valid
    state.auth.is_authenticated = True
    state.auth.customer_id = 1
    assert state.auth.is_valid_otp_session(now) is False
    assert state.to_auth_context().is_otp_verified(now) is False

    # Valid OTP session before expiry
    state.auth.auth_method = "otp_verified"
    state.auth.auth_stage = "verified"
    state.auth.authenticated_at = now
    state.auth.auth_expires_at = now + timedelta(minutes=15)
    assert state.auth.is_valid_otp_session(now) is True
    assert state.to_auth_context().is_otp_verified(now) is True

    # Expired OTP session
    expired_time = now + timedelta(minutes=16)
    assert state.auth.is_valid_otp_session(expired_time) is False
    assert state.to_auth_context().is_otp_verified(expired_time) is False


@pytest.mark.asyncio
async def test_customer_repository_get_verified_by_mobile() -> None:
    await seed_database()
    settings = Settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    repo = CustomerRepository(session_factory)
    unverified_code = f"CUST-UNV-{uuid4().hex[:6]}"
    unverified_mobile = "7000011111"

    try:
        verified = await repo.get_verified_by_mobile("9876543210")
        assert verified is not None
        assert verified.customer_code == "CUST-101"
        assert verified.is_phone_verified is True

        async with session_factory() as session:
            async with session.begin():
                session.add(
                    Customer(
                        customer_code=unverified_code,
                        full_name="Unverified Test User",
                        mobile_number=unverified_mobile,
                        email=f"{unverified_code.lower()}@example.com",
                        is_phone_verified=False,
                    )
                )

        assert await repo.get_by_mobile(unverified_mobile) is not None
        assert await repo.get_verified_by_mobile(unverified_mobile) is None
    finally:
        async with session_factory() as session:
            async with session.begin():
                await session.execute(
                    delete(Customer).where(Customer.customer_code == unverified_code)
                )
        await engine.dispose()


@pytest.mark.asyncio
async def test_redis_session_lock_and_cross_session_otp_rate_limits() -> None:
    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client=redis_client, ttl_seconds=60)
    sid = f"lock-test-{uuid4().hex}"
    mobile_hmac = hash_mobile_for_rate_limit(f"98{uuid4().int % 10**8:08d}", "k" * 40)

    try:
        # Per-session lock prevents concurrent entry and times out cleanly
        token = await store.acquire_session_lock(sid, ttl_seconds=10, wait_timeout=1.0)
        with pytest.raises(SessionLockTimeoutError):
            await store.acquire_session_lock(sid, ttl_seconds=10, wait_timeout=0.15, poll_interval=0.03)
        await store.release_session_lock(sid, token)

        # Context manager serializes two concurrent coroutines cleanly
        order: list[str] = []

        async def worker(name: str) -> None:
            async with store.session_lock(sid, ttl_seconds=10, wait_timeout=2.0):
                order.append(f"{name}:start")
                await asyncio.sleep(0.05)
                order.append(f"{name}:end")

        await asyncio.gather(worker("a"), worker("b"))
        assert (order == ["a:start", "a:end", "b:start", "b:end"]) or (
            order == ["b:start", "b:end", "a:start", "a:end"]
        )

        # Cross-session send throttle
        ok1, c1 = await store.check_and_increment_otp_send(mobile_hmac, max_sends=2, window_seconds=60)
        ok2, c2 = await store.check_and_increment_otp_send(mobile_hmac, max_sends=2, window_seconds=60)
        ok3, c3 = await store.check_and_increment_otp_send(mobile_hmac, max_sends=2, window_seconds=60)
        assert (ok1, c1) == (True, 1)
        assert (ok2, c2) == (True, 2)
        assert (ok3, c3) == (False, 3)

        # Cross-session failure lockout & clear
        assert await store.is_otp_failure_locked(mobile_hmac, max_failures=2) is False
        locked1, fc1 = await store.record_otp_failure(mobile_hmac, max_failures=2, window_seconds=60)
        locked2, fc2 = await store.record_otp_failure(mobile_hmac, max_failures=2, window_seconds=60)
        assert (locked1, fc1) == (False, 1)
        assert (locked2, fc2) == (True, 2)
        assert await store.is_otp_failure_locked(mobile_hmac, max_failures=2) is True

        await store.clear_otp_failures(mobile_hmac)
        assert await store.is_otp_failure_locked(mobile_hmac, max_failures=2) is False
    finally:
        await redis_client.delete(
            store.lock_key_for(sid),
            store._otp_send_rl_key(mobile_hmac),
            store._otp_fail_rl_key(mobile_hmac),
        )
        await close_redis_client(redis_client)
