"""Milestone 32 adversarial security and concurrency hardening tests.

Covers all 6 M32 verification domains strictly offline (real local Redis & PostgreSQL
with deterministic `finally:` cleanup; zero live provider calls):
1. Auth/OTP/Logging/Routes (`M32-SEC-01`, `M32-SEC-04`)
2. Anti-resurrection & CAS (`M32-SEC-02`, `M32-CONC-02`)
3. Cancellation-proof shielded mutex & cleanup (`M32-CONC-01`, `M32-CONC-03`)
4. Binary protocol typed/non-contiguous `memoryview` (`M32-SEC-03` / `M31-G3-L1`)
5. PostgreSQL row/advisory locking & IDOR isolation
6. Benchmark report redaction, truncation safety, and linear ReDoS bounds (`M32-SEC-05`)
"""

from __future__ import annotations

from array import array
import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import time
from typing import Any, Optional
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete, select
from starlette.websockets import WebSocketDisconnect

from app.agents import auth_agent as auth_agent_mod
from app.agents.auth_agent import AuthAgent
from app.agents.order_agent import OrderAgent
from app.benchmark.reporting import (
    ReportSafetyError,
    assert_report_safe,
    sanitize_benchmark_text,
)
from app.contracts.agent_contracts import (
    AgentInput,
    AuthContext,
    ConversationContextSnapshot,
    ExtractedEntities,
    OTPChallengeSnapshot,
)
from app.contracts.session_contracts import OTPChallengeState, SessionState
from app.contracts.stt_contracts import STTResult
from app.contracts.voice_contracts import TTSResult
from app.core.async_safety import drain_tasks_shielded, run_shielded_cleanup
from app.core.config import Settings
from app.core.logging import JsonFormatter, get_session_id, sanitize_log_text
from app.core.security import is_valid_session_id, sanitize_header_id
from app.db.models import Complaint, Customer, Order, Refund
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.main import create_app
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.repositories.complaint_repository import (
    ComplaintOrderNotFoundError,
    ComplaintRepository,
    DuplicateOpenComplaintError,
)
from app.repositories.customer_repository import CustomerRepository
from app.repositories.order_repository import (
    OrderBusinessRuleError,
    OrderNotFoundError,
    OrderRepository,
)
from app.repositories.refund_repository import (
    RefundBusinessRuleError,
    RefundNotFoundError,
    RefundRepository,
)
from app.services.otp import generate_decoy_challenge_hash, hash_mobile_for_rate_limit
from app.services.otp.mock_delivery import MockOTPDeliveryService
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import (
    RedisSessionStore,
    SessionNotFoundError,
)
from app.services.streaming.lifecycle import ActiveStreamRegistry, TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
from app.services.streaming.llm.events import LLMCapabilities, ProviderDelta
from app.services.streaming.llm.grounding import GroundedStreamRequest
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
    FRAME_UPLINK,
    ProtocolValidationError,
    build_json_envelope,
    pack_binary_frame,
    unpack_binary_frame,
    validate_binary_frame_fields,
)
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.base import STTSessionConfig
from app.services.streaming.stt.providers.groq_whisper import GroqWhisperBatchSTTProvider
from app.services.streaming.stt.providers.sarvam import (
    SarvamSaarasStreamingProvider,
    _SENTINEL as _SARVAM_SENTINEL,
)
from app.services.streaming.tts.base import StreamingTTSProvider, StreamingTTSSession, TTSSessionConfig
from app.services.streaming.tts.events import (
    TTSCapabilities,
    TTSSessionEndEvent,
)
from app.services.streaming.tts.router import TTSProviderRouter
from app.services.stt import STTService
from app.services.tts import TTSService


def _make_settings(**overrides: Any) -> Settings:
    overrides.setdefault("enable_live_provider_tests", False)
    return Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"m32-secret-{uuid4().hex}-padding-0000",
        cors_origins="http://localhost:5173,http://127.0.0.1:5173",
        **overrides,
    )


class _StubSTT(STTService):
    provider_name = "stub"

    async def transcribe(
        self, audio_bytes: bytes, filename: str = "a.webm", content_type: Optional[str] = None
    ) -> STTResult:
        _ = (audio_bytes, filename, content_type)
        return STTResult(text="Where is my order ORD-1002?", is_valid=True, latency_ms=2.0)


class _StubTTS(TTSService):
    provider_name = "stub"

    async def synthesize(self, text: str) -> TTSResult:
        _ = text
        return TTSResult(
            audio_bytes=b"ID3\x04\x00m32",
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=1.0,
        )


# ---------------------------------------------------------------------------
# Domain 1 — Auth / OTP / Logging / Routes (M32-SEC-01, M32-SEC-04)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m32_sec01_atomic_incr_expire_lua_self_heals_and_validates_args() -> None:
    settings = _make_settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60, key_prefix=f"test:m32:{uuid4().hex}:")
    mobile_hmac = f"hmac-{uuid4().hex}"
    send_key = store._otp_send_rl_key(mobile_hmac)
    fail_key = store._otp_fail_rl_key(mobile_hmac)

    try:
        for bad_val in (0, -1, True, False):
            with pytest.raises(ValueError):
                await store.check_and_increment_otp_send(
                    mobile_hmac, max_sends=bad_val, window_seconds=60  # type: ignore[arg-type]
                )
            with pytest.raises(ValueError):
                await store.check_and_increment_otp_send(
                    mobile_hmac, max_sends=3, window_seconds=bad_val  # type: ignore[arg-type]
                )
            with pytest.raises(ValueError):
                await store.is_otp_failure_locked(
                    mobile_hmac, max_failures=bad_val  # type: ignore[arg-type]
                )
            with pytest.raises(ValueError):
                await store.record_otp_failure(
                    mobile_hmac, max_failures=bad_val, window_seconds=60  # type: ignore[arg-type]
                )
            with pytest.raises(ValueError):
                await store.record_otp_failure(
                    mobile_hmac, max_failures=3, window_seconds=bad_val  # type: ignore[arg-type]
                )

        allowed1, count1 = await store.check_and_increment_otp_send(
            mobile_hmac, max_sends=3, window_seconds=120
        )
        assert allowed1 is True and count1 == 1
        assert await redis_client.ttl(send_key) > 0

        # Simulate pre-existing key with missing TTL (-1) -> next Lua INCR self-heals TTL.
        await redis_client.persist(send_key)
        assert await redis_client.ttl(send_key) == -1
        allowed2, count2 = await store.check_and_increment_otp_send(
            mobile_hmac, max_sends=3, window_seconds=120
        )
        assert allowed2 is True and count2 == 2
        assert await redis_client.ttl(send_key) > 0

        locked1, fcount1 = await store.record_otp_failure(
            mobile_hmac, max_failures=3, window_seconds=90
        )
        assert locked1 is False and fcount1 == 1
        assert await redis_client.ttl(fail_key) > 0

        await redis_client.persist(fail_key)
        assert await redis_client.ttl(fail_key) == -1
        locked2, fcount2 = await store.record_otp_failure(
            mobile_hmac, max_failures=3, window_seconds=90
        )
        assert locked2 is False and fcount2 == 2
        assert await redis_client.ttl(fail_key) > 0
    finally:
        await redis_client.delete(send_key, fail_key)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_m32_sec04_decoy_otp_runs_verify_otp_hash_and_never_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    real_verify = auth_agent_mod.verify_otp_hash

    def _spy_verify(*args: Any, **kwargs: Any) -> bool:
        calls.append({"args": args, "kwargs": kwargs})
        return real_verify(*args, **kwargs)

    monkeypatch.setattr(auth_agent_mod, "verify_otp_hash", _spy_verify)

    settings = _make_settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    try:
        agent = AuthAgent(
            CustomerRepository(session_factory),
            otp_delivery=MockOTPDeliveryService(),
            otp_secret_key=settings.otp_secret_key,
        )
        salt, decoy_hash = generate_decoy_challenge_hash(settings.otp_secret_key)
        now = datetime.now(timezone.utc)
        auth_ctx = AuthContext(
            is_authenticated=False,
            auth_stage="otp_pending",
            auth_method="none",
            mobile_number_masked="******0000",
            otp_challenge=OTPChallengeSnapshot(
                pending_customer_id=None,
                pending_customer_name=None,
                pending_mobile_masked="******0000",
                mobile_hmac=hash_mobile_for_rate_limit("9999990000", settings.otp_secret_key),
                otp_hash=decoy_hash,
                otp_salt=salt,
                is_decoy=True,
                expires_at=now + timedelta(minutes=3),
                sent_at=now,
                verify_attempts=0,
                resend_count=0,
            ),
        )
        output = await agent.verify_typed_otp(
            session_id=f"m32-decoy-{uuid4().hex}",
            otp_code="123456",
            auth_context=auth_ctx,
            now=now,
        )
        assert len(calls) == 1
        assert calls[0]["kwargs"]["customer_id"] == 0
        assert output.status == "otp_required"
        assert output.error is not None and output.error.code == "invalid_otp"
        assert output.context_updates is not None
        assert output.context_updates.auth_update is not None
        assert output.context_updates.auth_update.is_authenticated is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_m32_sec04_mock_otp_delivery_prunes_expired_and_caps_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError):
        MockOTPDeliveryService(max_entries=0)

    clock = {"now": 100.0}
    monkeypatch.setattr("app.services.otp.mock_delivery.time.monotonic", lambda: clock["now"])

    svc = MockOTPDeliveryService(max_entries=3)
    await svc.send_otp(session_id="s1", mobile_number="9876543210", otp_code="111111", ttl_seconds=2)
    await svc.send_otp(session_id="s2", mobile_number="9876543211", otp_code="222222", ttl_seconds=60)
    await svc.send_otp(session_id="s3", mobile_number="9876543212", otp_code="333333", ttl_seconds=60)
    assert len(svc._store) == 3

    # Expire s1 -> inserting s4 prunes s1 while preserving s2 & s3.
    clock["now"] = 103.0
    await svc.send_otp(session_id="s4", mobile_number="9876543213", otp_code="444444", ttl_seconds=60)
    assert list(svc._store.keys()) == ["s2", "s3", "s4"]

    # All active -> inserting s5 evicts oldest (s2) and caps at max_entries=3.
    await svc.send_otp(session_id="s5", mobile_number="9876543214", otp_code="555555", ttl_seconds=60)
    assert list(svc._store.keys()) == ["s3", "s4", "s5"]
    assert svc.get_dev_otp("s2") is None
    assert svc.get_dev_otp("s5") == "555555"


def test_m32_sec04_log_sanitization_redacts_secrets_preserves_dates_and_is_linear() -> None:
    raw = (
        "Authorization: Bearer topsecretjwt123 xi-api-key: xi-livekey12345 "
        "api_key=my_secret_value password='pw value' gsk_abcdefgh12345 "
        "sk-abcdefgh12345 AIzaAbCdEfGh12345 phone 9876543210 "
        "otp is 654321 code 2027-01-02"
    )
    cleaned = sanitize_log_text(raw)
    for leaked in (
        "topsecretjwt123",
        "xi-livekey12345",
        "my_secret_value",
        "pw value",
        "gsk_abcdefgh12345",
        "sk-abcdefgh12345",
        "AIzaAbCdEfGh12345",
        "9876543210",
        "654321",
    ):
        assert leaked not in cleaned, f"Leaked secret/PII: {leaked!r} in {cleaned!r}"
    assert "2027-01-02" in cleaned
    assert "******3210" in cleaned
    assert "[REDACTED_OTP]" in cleaned

    record = logging.LogRecord(
        name="m32.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=raw,
        args=(),
        exc_info=None,
    )
    record.data = {"xi-api-key": "xi-secret-99999", "twilio_auth_token": "tw-secret-888"}
    formatted = json.loads(JsonFormatter().format(record))
    assert "topsecretjwt123" not in formatted["message"]
    assert formatted["data"]["xi-api-key"] == "[REDACTED]"
    assert formatted["data"]["twilio_auth_token"] == "[REDACTED]"

    hostile = "Authorization: Bearer " + ("a" * 50_000) + " "
    t0 = time.perf_counter()
    redacted_hostile = sanitize_log_text(hostile)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25
    assert "aaaa" not in redacted_hostile


def test_m32_sec04_session_id_header_validation_rest_and_ws() -> None:
    for bad in (
        "", ".", "..", "a..b", "bad id", "bad/id", "bad$id",
        "abc\n", "abc\r\n", "\nabc", "x" * 129, None, 123,
    ):
        assert is_valid_session_id(bad) is False
    assert is_valid_session_id("sess_01-abc.def") is True

    for bad_hdr in ("", "bad\r\nid", "valid-123\n", "bad header", "h" * 129, None):
        assert sanitize_header_id(bad_hdr) is None
    assert sanitize_header_id("req:01-abc_def.2") == "req:01-abc_def.2"

    app = create_app(settings=_make_settings())
    observed_handler_sids: list[Optional[str]] = []

    @app.get("/__test_ctx/{session_id}")
    async def _probe_ctx(session_id: str) -> dict[str, Any]:
        _ = session_id
        sid_val = get_session_id()
        observed_handler_sids.append(sid_val)
        return {"session_id": sid_val}

    with TestClient(app) as client:
        for bad_sid in ("bad$id", "a..b", "bad%20id"):
            r_del = client.delete(f"/api/v1/sessions/{bad_sid}")
            assert r_del.status_code == 400
            r_voice = client.post(
                f"/api/v1/sessions/{bad_sid}/voice",
                files={"audio": ("u.wav", b"RIFF0000WAVE", "audio/wav")},
            )
            assert r_voice.status_code == 400
            r_verify = client.post(
                f"/api/v1/sessions/{bad_sid}/auth/otp/verify",
                json={"otp": "123456"},
            )
            assert r_verify.status_code == 400
            r_resend = client.post(f"/api/v1/sessions/{bad_sid}/auth/otp/resend")
            assert r_resend.status_code == 400
            r_dev = client.get(f"/api/v1/dev/otp/{bad_sid}")
            assert r_dev.status_code == 400

        r_hdr = client.get(
            "/__test_ctx/bad$session",
            headers={"X-Request-ID": "bad header with spaces", "X-Session-ID": "bad$session"},
        )
        assert r_hdr.status_code == 200
        assert r_hdr.json()["session_id"] is None
        assert observed_handler_sids == [None]
        assert r_hdr.headers["X-Request-ID"] != "bad header with spaces"
        assert sanitize_header_id(r_hdr.headers["X-Request-ID"]) is not None

        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with client.websocket_connect(
                "/api/v1/sessions/bad$id/stream",
                headers={"Origin": "http://localhost:5173"},
            ):
                pass
        assert ws_exc.value.code == 1008


# ---------------------------------------------------------------------------
# Domain 2 — Anti-Resurrection & CAS (M32-SEC-02, M32-CONC-02)
# ---------------------------------------------------------------------------


class _PausingClassifier(IntentClassifier):
    def __init__(self, entered: asyncio.Event, release: asyncio.Event) -> None:
        self._entered = entered
        self._release = release

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        _ = (transcript, session_state)
        self._entered.set()
        await self._release.wait()
        return IntentClassification(
            intent="clarify",
            confidence=0.9,
            sub_action=None,
            entities=ExtractedEntities(),
            is_ambiguous=False,
        )


class _PausingAuthAgent(AuthAgent):
    def __init__(self, *args: Any, entered: asyncio.Event, release: asyncio.Event, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._entered = entered
        self._release = release

    async def verify_typed_otp(self, **kwargs: Any):  # type: ignore[override]
        self._entered.set()
        await self._release.wait()
        return await super().verify_typed_otp(**kwargs)

    async def resend_otp(self, **kwargs: Any):  # type: ignore[override]
        self._entered.set()
        await self._release.wait()
        return await super().resend_otp(**kwargs)


@pytest.mark.asyncio
async def test_m32_sec02_delete_during_paused_turn_verify_resend_never_resurrects_session() -> None:
    settings = _make_settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=120, key_prefix=f"test:m32cas:{uuid4().hex}:")
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    otp_delivery = MockOTPDeliveryService()
    sids: list[str] = []

    try:
        # 1. DELETE during paused run_turn -> SessionNotFoundError, zero resurrection.
        sid1 = f"m32-turn-{uuid4().hex}"
        sids.append(sid1)
        await store.create_session(session_id=sid1)
        entered1, release1 = asyncio.Event(), asyncio.Event()
        graph1 = OrchestratorGraph(
            session_store=store,
            classifier=_PausingClassifier(entered1, release1),
            settings=settings,
            otp_delivery=otp_delivery,
        )
        turn_task = asyncio.create_task(graph1.run_turn(sid1, "hello there"))
        await asyncio.wait_for(entered1.wait(), timeout=2.0)
        await store.delete_session(sid1)
        release1.set()
        with pytest.raises(SessionNotFoundError):
            await turn_task
        assert await store.exists(sid1) is False

        # 2. DELETE during paused verify_otp_for_session -> SessionNotFoundError + dev OTP cleared.
        sid2 = f"m32-verify-{uuid4().hex}"
        sids.append(sid2)
        state2 = await store.create_session(session_id=sid2)
        now = datetime.now(timezone.utc)
        salt, decoy_hash = generate_decoy_challenge_hash(settings.otp_secret_key)
        state2.auth.auth_stage = "otp_pending"
        state2.auth.otp_challenge = OTPChallengeState(
            pending_customer_id=None,
            pending_customer_name=None,
            pending_mobile_masked="******0000",
            mobile_hmac=hash_mobile_for_rate_limit("9999990001", settings.otp_secret_key),
            otp_hash=decoy_hash,
            otp_salt=salt,
            is_decoy=True,
            expires_at=now + timedelta(minutes=3),
            sent_at=now - timedelta(seconds=60),
            verify_attempts=0,
            resend_count=0,
        )
        await store.save_session(state2)
        await otp_delivery.send_otp(
            session_id=sid2, mobile_number="9999990001", otp_code="123456", ttl_seconds=60
        )

        entered2, release2 = asyncio.Event(), asyncio.Event()
        pausing_auth2 = _PausingAuthAgent(
            CustomerRepository(session_factory),
            otp_delivery=otp_delivery,
            otp_secret_key=settings.otp_secret_key,
            entered=entered2,
            release=release2,
        )
        graph2 = OrchestratorGraph(
            session_store=store,
            classifier=_PausingClassifier(asyncio.Event(), asyncio.Event()),
            settings=settings,
            agents={"auth": pausing_auth2},
            otp_delivery=otp_delivery,
        )
        verify_task = asyncio.create_task(graph2.verify_otp_for_session(sid2, "000000", now=now))
        await asyncio.wait_for(entered2.wait(), timeout=2.0)
        await store.delete_session(sid2)
        release2.set()
        with pytest.raises(SessionNotFoundError):
            await verify_task
        assert await store.exists(sid2) is False
        assert otp_delivery.get_dev_otp(sid2) is None

        # 3. DELETE during paused resend_otp_for_session -> SessionNotFoundError + dev OTP cleared.
        sid3 = f"m32-resend-{uuid4().hex}"
        sids.append(sid3)
        state3 = await store.create_session(session_id=sid3)
        state3.auth.auth_stage = "otp_pending"
        state3.auth.otp_challenge = state2.auth.otp_challenge.model_copy(deep=True)
        await store.save_session(state3)
        await otp_delivery.send_otp(
            session_id=sid3, mobile_number="9999990001", otp_code="654321", ttl_seconds=60
        )

        entered3, release3 = asyncio.Event(), asyncio.Event()
        pausing_auth3 = _PausingAuthAgent(
            CustomerRepository(session_factory),
            otp_delivery=otp_delivery,
            otp_secret_key=settings.otp_secret_key,
            entered=entered3,
            release=release3,
        )
        graph3 = OrchestratorGraph(
            session_store=store,
            classifier=_PausingClassifier(asyncio.Event(), asyncio.Event()),
            settings=settings,
            agents={"auth": pausing_auth3},
            otp_delivery=otp_delivery,
        )
        resend_task = asyncio.create_task(graph3.resend_otp_for_session(sid3, now=now))
        await asyncio.wait_for(entered3.wait(), timeout=2.0)
        await store.delete_session(sid3)
        release3.set()
        with pytest.raises(SessionNotFoundError):
            await resend_task
        assert await store.exists(sid3) is False
        assert otp_delivery.get_dev_otp(sid3) is None
    finally:
        for sid in sids:
            await store.delete_session(sid)
        await engine.dispose()
        await close_redis_client(redis_client)


def test_m32_sec02_ended_session_returns_404_on_voice_verify_and_resend() -> None:
    app = create_app(settings=_make_settings())
    stt_calls = 0

    class _CountingStubSTT(_StubSTT):
        async def transcribe(
            self, audio_bytes: bytes, filename: str = "a.webm", content_type: Optional[str] = None
        ) -> STTResult:
            nonlocal stt_calls
            stt_calls += 1
            return await super().transcribe(audio_bytes, filename=filename, content_type=content_type)

    with TestClient(app) as client:
        app.state.stt_service = _CountingStubSTT()
        app.state.tts_service = _StubTTS()
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            async def _mark_ended() -> None:
                st = await app.state.session_store.get_session(sid)
                assert st is not None
                st.status = "ended"
                await app.state.session_store.save_session(st)

            client.portal.call(_mark_ended)

            r_voice = client.post(
                f"/api/v1/sessions/{sid}/voice",
                files={"audio": ("u.wav", b"RIFF0000WAVE", "audio/wav")},
            )
            assert r_voice.status_code == 404
            assert stt_calls == 0
            r_verify = client.post(
                f"/api/v1/sessions/{sid}/auth/otp/verify",
                json={"otp": "123456"},
            )
            assert r_verify.status_code == 404
            r_resend = client.post(f"/api/v1/sessions/{sid}/auth/otp/resend")
            assert r_resend.status_code == 404
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


# ---------------------------------------------------------------------------
# Domain 3 — Cancellation-Proof Shielded Mutex & Cleanup (M32-CONC-01, M32-CONC-03)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m32_conc01_session_lock_releases_under_triple_raw_cancel() -> None:
    settings = _make_settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60, key_prefix=f"test:m32lock:{uuid4().hex}:")
    sid = f"m32-lock-{uuid4().hex}"
    lock_key = store.lock_key_for(sid)
    entered = asyncio.Event()
    release_eval = asyncio.Event()
    eval_started = asyncio.Event()
    real_eval = redis_client.eval

    async def _slow_eval(script: str, numkeys: int, *keys_and_args: Any) -> Any:
        if keys_and_args and keys_and_args[0] == lock_key:
            eval_started.set()
            await release_eval.wait()
        return await real_eval(script, numkeys, *keys_and_args)

    redis_client.eval = _slow_eval  # type: ignore[method-assign]

    try:
        async def _hold_lock() -> None:
            async with store.session_lock(sid, ttl_seconds=30, wait_timeout=1.0):
                entered.set()
                await asyncio.sleep(10.0)

        holder = asyncio.create_task(_hold_lock())
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        holder.cancel()
        await asyncio.wait_for(eval_started.wait(), timeout=2.0)
        # Fire 2nd and 3rd raw cancels on separate loop ticks while shielded release is blocked.
        holder.cancel()
        await asyncio.sleep(0)
        assert not holder.done()
        holder.cancel()
        await asyncio.sleep(0)
        assert not holder.done()

        release_eval.set()
        with pytest.raises(asyncio.CancelledError):
            await holder
        assert await redis_client.exists(lock_key) == 0
    finally:
        redis_client.eval = real_eval  # type: ignore[method-assign]
        await redis_client.delete(lock_key)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_m32_conc01_acquire_session_lock_cancelled_mid_set_releases_lock() -> None:
    settings = _make_settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60, key_prefix=f"test:m32acq:{uuid4().hex}:")
    sid = f"m32-acq-{uuid4().hex}"
    lock_key = store.lock_key_for(sid)
    real_set = redis_client.set
    set_committed = asyncio.Event()
    allow_return = asyncio.Event()

    async def _slow_set(name: str, value: Any, *args: Any, **kwargs: Any) -> Any:
        res = await real_set(name, value, *args, **kwargs)
        if name == lock_key:
            set_committed.set()
            await allow_return.wait()
        return res

    redis_client.set = _slow_set  # type: ignore[method-assign]
    try:
        acq_task = asyncio.create_task(store.acquire_session_lock(sid, ttl_seconds=30, wait_timeout=2.0))
        await asyncio.wait_for(set_committed.wait(), timeout=2.0)
        assert await redis_client.exists(lock_key) == 1

        acq_task.cancel()
        allow_return.set()
        with pytest.raises(asyncio.CancelledError):
            await acq_task
        assert await redis_client.exists(lock_key) == 0
    finally:
        redis_client.set = real_set  # type: ignore[method-assign]
        await redis_client.delete(lock_key)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_m32_conc01_run_shielded_cleanup_timeout_and_cancel_propagation() -> None:
    async def _hang() -> None:
        await asyncio.sleep(5.0)

    t0 = time.perf_counter()
    completed, result = await run_shielded_cleanup(_hang(), timeout=0.08, suppress_exceptions=True)
    assert completed is False and result is None
    assert time.perf_counter() - t0 < 0.5

    started = asyncio.Event()
    finished = asyncio.Event()
    release = asyncio.Event()

    async def _cleanup() -> None:
        started.set()
        await release.wait()
        finished.set()

    outer = asyncio.create_task(run_shielded_cleanup(_cleanup(), timeout=1.0))
    await asyncio.wait_for(started.wait(), timeout=2.0)
    outer.cancel()
    await asyncio.sleep(0)
    assert not outer.done()
    outer.cancel()
    await asyncio.sleep(0)
    assert not outer.done()
    assert not finished.is_set()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert finished.is_set()

    # drain_tasks_shielded returns True when already done and retrieves failing task exception cleanly.
    import gc

    loop = asyncio.get_running_loop()
    prev_handler = loop.get_exception_handler()
    loop_errors: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _lp, ctx: loop_errors.append(ctx))
    try:
        async def _boom() -> None:
            raise RuntimeError("expected failure")

        failing = asyncio.create_task(_boom())
        await asyncio.sleep(0)
        assert failing.done()
        assert await drain_tasks_shielded([failing], timeout=0.5) is True
        del failing
        gc.collect()
        await asyncio.sleep(0)
        assert loop_errors == []
    finally:
        loop.set_exception_handler(prev_handler)

    # M32-G2-M1: suppress_exceptions=True swallows task RuntimeError; False propagates it.
    assert await run_shielded_cleanup(_boom(), timeout=0.5, suppress_exceptions=True) == (False, None)
    with pytest.raises(RuntimeError, match="expected failure"):
        await run_shielded_cleanup(_boom(), timeout=0.5, suppress_exceptions=False)

    # M32-G2-M1: external cancel + task raising RuntimeError MUST still raise CancelledError.
    ext_started = asyncio.Event()
    ext_release = asyncio.Event()

    async def _cancel_then_boom() -> None:
        ext_started.set()
        await ext_release.wait()
        raise RuntimeError("boom after cancel")

    ext_task = asyncio.create_task(
        run_shielded_cleanup(_cancel_then_boom(), timeout=1.0, suppress_exceptions=False)
    )
    await asyncio.wait_for(ext_started.wait(), timeout=2.0)
    ext_task.cancel()
    await asyncio.sleep(0)
    assert not ext_task.done()
    ext_release.set()
    with pytest.raises(asyncio.CancelledError):
        await ext_task

    # M32-G2-M1: internal CancelledError inside coro is NOT misclassified as external cancel.
    async def _internal_cancel() -> None:
        raise asyncio.CancelledError()

    assert await run_shielded_cleanup(_internal_cancel(), timeout=0.5, suppress_exceptions=True) == (False, None)
    assert await run_shielded_cleanup(_internal_cancel(), timeout=0.5, suppress_exceptions=False) == (False, None)


@pytest.mark.asyncio
async def test_m32_conc01_sarvam_and_groq_stt_close_push_sentinel_under_double_cancel() -> None:
    # Sarvam
    ws_closing = asyncio.Event()
    allow_ws_close = asyncio.Event()
    ws_closed = False

    class _SlowWS:
        async def close(self) -> None:
            nonlocal ws_closed
            ws_closing.set()
            await allow_ws_close.wait()
            ws_closed = True

    sarvam_provider = SarvamSaarasStreamingProvider(api_key="test-key-12345")
    sarvam_session = sarvam_provider.create_session(
        STTSessionConfig(
            session_id="s-sarvam",
            turn_id="t-1",
            generation_id=1,
            language="en-IN",
            sample_rate=16000,
        )
    )
    sarvam_session._ws = _SlowWS()  # type: ignore[attr-defined]
    s_close_task = asyncio.create_task(sarvam_session.close())
    await asyncio.wait_for(ws_closing.wait(), timeout=2.0)
    s_close_task.cancel()
    await asyncio.sleep(0)
    assert not s_close_task.done()
    s_close_task.cancel()
    await asyncio.sleep(0)
    assert not s_close_task.done()
    allow_ws_close.set()
    with pytest.raises(asyncio.CancelledError):
        await s_close_task
    assert ws_closed is True
    assert sarvam_session._event_queue.get_nowait() is _SARVAM_SENTINEL  # type: ignore[attr-defined]

    # Groq batch STT
    class _FakeGroqSTT:
        _api_key = "gsk_fake_key_1234567890"

    groq_provider = GroqWhisperBatchSTTProvider(groq_service=_FakeGroqSTT())  # type: ignore[arg-type]
    groq_session = groq_provider.create_session(
        STTSessionConfig(
            session_id="s-groq",
            turn_id="t-1",
            generation_id=1,
            language="en",
            sample_rate=16000,
        )
    )
    bg_started = asyncio.Event()
    bg_cancelling = asyncio.Event()
    bg_allow_cancel = asyncio.Event()

    async def _stubborn_bg() -> None:
        bg_started.set()
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            bg_cancelling.set()
            await bg_allow_cancel.wait()
            raise

    groq_session._transcribe_task = asyncio.create_task(_stubborn_bg())  # type: ignore[attr-defined]
    await asyncio.wait_for(bg_started.wait(), timeout=2.0)
    g_close_task = asyncio.create_task(groq_session.close())
    await asyncio.wait_for(bg_cancelling.wait(), timeout=2.0)
    g_close_task.cancel()
    await asyncio.sleep(0)
    assert not g_close_task.done()
    g_close_task.cancel()
    await asyncio.sleep(0)
    assert not g_close_task.done()
    bg_allow_cancel.set()
    with pytest.raises(asyncio.CancelledError):
        await g_close_task
    assert groq_session._sentinel_pushed is True  # type: ignore[attr-defined]


class _FakeStubStore:
    def __init__(self, sid: str) -> None:
        self._s = SessionState(session_id=sid)

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        return self._s if session_id == self._s.session_id else None


class _FakeWS:
    def __init__(self) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = (code, reason)


class _FakeOutcomeOrchestrator:
    def __init__(self, sid: str) -> None:
        self._outcome = StreamingTurnOutcome(
            committed=True,
            route="order",
            action_performed="track",
            result=OrchestratorResult(
                session_id=sid,
                response_text="Your order ORD-101 is in transit.",
                intent="order",
                status="success",
                requires_auth=False,
                agent_name="order_agent",
                sub_action="track",
                structured_data={"order_id": "ORD-101", "status": "shipped", "item_name": "Lamp"},
            ),
            is_authenticated=False,
        )

    async def run_streaming_turn_commit(
        self,
        session_id: str,
        text: str,
        *,
        cancel_token: TurnCancellationToken,
        response_id: Optional[str] = None,
    ) -> StreamingTurnOutcome:
        _ = (session_id, text, cancel_token, response_id)
        return self._outcome


class _FakeTTSSession(StreamingTTSSession):
    def __init__(
        self,
        caps: TTSCapabilities,
        closed_flag: dict[str, bool],
        started_event: Optional[asyncio.Event] = None,
    ) -> None:
        self._caps = caps
        self._done = asyncio.Event()
        self._closed_flag = closed_flag
        self._started_event = started_event

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._caps

    @property
    def is_closed(self) -> bool:
        return self._closed_flag["closed"]

    async def start(self) -> None:
        if self._started_event is not None:
            self._started_event.set()
        return None

    async def send_text(self, text: str, *, flush: bool = False) -> None:
        _ = (text, flush)

    async def finish_input(self) -> None:
        self._done.set()

    async def events(self):
        await self._done.wait()
        yield TTSSessionEndEvent(reason="eos")

    async def cancel(self, reason: str = "cancelled") -> None:
        _ = reason
        self._closed_flag["closed"] = True
        self._done.set()

    async def close(self) -> None:
        self._closed_flag["closed"] = True
        self._done.set()


class _FakeTTSProvider(StreamingTTSProvider):
    def __init__(
        self,
        closed_flag: dict[str, bool],
        started_event: Optional[asyncio.Event] = None,
    ) -> None:
        self._closed_flag = closed_flag
        self._started_event = started_event
        self._caps = TTSCapabilities(
            provider_name="mock",
            model_name="mock-v1",
            supports_streaming_input=True,
            supports_streaming_output=True,
            supports_alignment=False,
            supports_server_cancel=True,
            supported_codecs=(CODEC_PCM_S16LE_24K,),
            supported_sample_rates=(24000,),
            max_chars_per_message=500,
        )

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._caps

    @property
    def is_configured(self) -> bool:
        return True

    def create_session(
        self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
    ) -> StreamingTTSSession:
        _ = (config, cancel_token)
        return _FakeTTSSession(self._caps, self._closed_flag, self._started_event)

    async def close(self) -> None:
        return None


class _DoubleCancelLLMProvider(StreamingLLMProvider):
    def __init__(self) -> None:
        self.first_token_sent = asyncio.Event()
        self.aclose_started = asyncio.Event()
        self.aclose_release = asyncio.Event()
        self.provider_gen_closed = False
        self._caps = LLMCapabilities(
            provider_name="mock",
            model_name="mock-m32",
            supports_token_streaming=True,
            supports_cancellation=True,
        )

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return "mock-m32"

    @property
    def capabilities(self) -> LLMCapabilities:
        return self._caps

    @property
    def is_configured(self) -> bool:
        return True

    def stream_response(
        self,
        request: GroundedStreamRequest,
        *,
        cancel_token: TurnCancellationToken,
    ) -> AsyncIterator[ProviderDelta]:
        _ = (request, cancel_token)
        provider = self

        class _Gen:
            def __init__(self) -> None:
                self._step = 0

            def __aiter__(self) -> "_Gen":
                return self

            async def __anext__(self) -> ProviderDelta:
                if self._step == 0:
                    self._step = 1
                    provider.first_token_sent.set()
                    return ProviderDelta(text="Your order is on the way. ")
                await asyncio.sleep(5.0)
                raise StopAsyncIteration

            async def aclose(self) -> None:
                provider.aclose_started.set()
                await provider.aclose_release.wait()
                provider.provider_gen_closed = True

        return _Gen()  # type: ignore[return-value]

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_m32_conc03_coordinator_outer_finally_survives_double_raw_cancel() -> None:
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: loop_errors.append(ctx))

    sid = f"m32-coord-{uuid4().hex}"
    tts_closed = {"closed": False}
    tts_started = asyncio.Event()
    llm = _DoubleCancelLLMProvider()
    router = TTSProviderRouter(
        providers={"mock": _FakeTTSProvider(tts_closed, tts_started)},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    settings = _make_settings(
        streaming_llm_enabled=True,
        streaming_tts_enabled=True,
        tts_provider="mock",
        tts_first_clause_min_chars=8,
        tts_subsequent_clause_min_chars=8,
        tts_buffer_max_delay_ms=30,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_FakeOutcomeOrchestrator(sid),  # type: ignore[arg-type]
        llm_provider=llm,
        settings=settings,
    )
    ws = _FakeWS()
    session = StreamingSessionManager(
        session_store=_FakeStubStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
    ).create_session(session_id=sid, websocket=ws)
    session.start_background_tasks()
    try:
        await session.handle_text_message(
            build_json_envelope(
                event_type="session.start",
                session_id=sid,
                turn_id=None,
                response_id=None,
                generation_id=0,
                seq=1,
                ts_ms=1,
                payload={"response_mode": "llm_stream"},
            )
        )
        token = TurnCancellationToken(generation_id=session.generation_fence.advance())
        from app.services.streaming.stt.events import STTTranscriptHandoff

        handoff = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-m32",
            generation_id=token.generation_id,
            provider="mock",
            mode="batch",
            text="Where is my order ORD-101?",
            is_valid=True,
            language="en",
            duration_seconds=1.2,
            stt_ms=1.0,
            raw_text="Where is my order ORD-101?",
        )
        task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=session,
                handoff=handoff,
                response_id="resp-m32",
                token=token,
            )
        )
        await asyncio.wait_for(llm.first_token_sent.wait(), timeout=2.0)
        await asyncio.wait_for(tts_started.wait(), timeout=2.0)

        task.cancel()
        await asyncio.wait_for(llm.aclose_started.wait(), timeout=2.0)
        # Double raw cancel on separate loop ticks while inside outer finally _outer_cleanup().
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        llm.aclose_release.set()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert llm.provider_gen_closed is True
        assert tts_closed["closed"] is True
        assert not token._children
        assert loop_errors == []
    finally:
        await session.cleanup(reason="test_done")
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_m32_conc01_active_stream_registry_close_all_isolates_failures() -> None:
    registry = ActiveStreamRegistry(max_concurrent_sessions=5)
    calls: list[str] = []

    class _FailingHandle:
        async def cleanup(self, reason: str = "server_shutdown") -> None:
            calls.append(f"fail:{reason}")
            raise RuntimeError("boom")

    class _GoodHandle:
        async def cleanup(self, reason: str = "server_shutdown") -> None:
            calls.append(f"good:{reason}")

    assert (await registry.try_register("s1", _FailingHandle()))[0] is True
    assert (await registry.try_register("s2", _GoodHandle()))[0] is True
    closed = await registry.close_all(reason="shutdown")
    assert closed == 1
    assert calls == ["fail:shutdown", "good:shutdown"]
    assert registry.active_count == 0


# ---------------------------------------------------------------------------
# Domain 4 — Binary Protocol Typed/Non-Contiguous memoryview (M32-SEC-03)
# ---------------------------------------------------------------------------


def test_m32_sec03_binary_frame_typed_and_multidim_memoryviews_and_rejections() -> None:
    samples = array("H", range(12))
    raw_bytes = samples.tobytes()

    packed = pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=1,
        ts_ms=10,
        payload=memoryview(samples),
    )
    arr_h = array("H")
    arr_h.frombytes(packed)
    frame_from_h = unpack_binary_frame(memoryview(arr_h))
    assert frame_from_h.payload == raw_bytes

    assert len(packed) % 4 == 0
    arr_i = array("I")
    arr_i.frombytes(packed)
    frame_from_i = unpack_binary_frame(memoryview(arr_i))
    assert frame_from_i.payload == raw_bytes

    # C-contiguous 2D view via cast((rows, cols))
    mv_2d = memoryview(bytearray(packed)).cast("B", shape=(len(packed) // 4, 4))
    frame_from_2d = unpack_binary_frame(mv_2d)
    assert frame_from_2d.payload == raw_bytes

    # Non-contiguous slice rejected cleanly
    non_contig = memoryview(bytearray(packed))[::2]
    with pytest.raises(ProtocolValidationError):
        unpack_binary_frame(non_contig)
    with pytest.raises(ProtocolValidationError):
        validate_binary_frame_fields(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=1,
            ts_ms=10,
            payload=non_contig,
        )

    # Released memoryview rejected cleanly
    released = memoryview(bytearray(packed))
    released.release()
    with pytest.raises(ProtocolValidationError):
        unpack_binary_frame(released)
    with pytest.raises(ProtocolValidationError):
        pack_binary_frame(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=1,
            ts_ms=10,
            payload=released,
        )


# ---------------------------------------------------------------------------
# Domain 5 — PostgreSQL Row/Advisory Locking & IDOR Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m32_postgres_concurrent_locking_and_idor_isolation() -> None:
    await seed_database()
    settings = _make_settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    order_repo = OrderRepository(session_factory)
    complaint_repo = ComplaintRepository(session_factory)
    refund_repo = RefundRepository(session_factory)
    order_agent = OrderAgent(order_repo)

    tag = uuid4().hex[:6].upper()
    ord_cancel = f"ORD-C{tag}"
    ord_comp = f"ORD-K{tag}"
    ord_ref = f"ORD-R{tag}"
    ref_id = f"REF-9{tag}"
    now = datetime.now(timezone.utc)

    try:
        async with session_factory() as session:
            customers = (await session.execute(select(Customer).order_by(Customer.id))).scalars().all()
            assert len(customers) >= 2
            cust_a, cust_b = customers[0].id, customers[1].id

        async with session_factory() as session:
            async with session.begin():
                session.add_all(
                    [
                        Order(
                            order_id=ord_cancel,
                            customer_id=cust_a,
                            item_name="M32 Lock Keyboard",
                            item_category="Electronics",
                            amount=Decimal("1999.00"),
                            status="confirmed",
                            payment_status="paid",
                            order_date=now - timedelta(days=1),
                            estimated_delivery=(now + timedelta(days=2)).date(),
                            return_window_days=7,
                        ),
                        Order(
                            order_id=ord_comp,
                            customer_id=cust_a,
                            item_name="M32 Lock Lamp",
                            item_category="Home",
                            amount=Decimal("899.00"),
                            status="delivered",
                            payment_status="paid",
                            order_date=now - timedelta(days=4),
                            delivered_at=now - timedelta(days=1),
                            return_window_days=7,
                        ),
                        Order(
                            order_id=ord_ref,
                            customer_id=cust_a,
                            item_name="M32 Lock Headset",
                            item_category="Electronics",
                            amount=Decimal("1499.00"),
                            status="cancelled",
                            payment_status="refund_pending",
                            order_date=now - timedelta(days=10),
                            return_window_days=7,
                        ),
                    ]
                )
                await session.flush()
                session.add(
                    Refund(
                        refund_id=ref_id,
                        order_id=ord_ref,
                        customer_id=cust_a,
                        amount=Decimal("1499.00"),
                        status="pending",
                        initiated_at=now - timedelta(days=8),
                        expected_by=(now - timedelta(days=2)).date(),
                        is_escalated=False,
                    )
                )

        # 1. 4 concurrent cancel_order -> 1 succeeds, 3 raise OrderBusinessRuleError, 1 refund row.
        cancel_results = await asyncio.gather(
            *[order_repo.cancel_order(ord_cancel, cust_a) for _ in range(4)],
            return_exceptions=True,
        )
        ok_cancels = [r for r in cancel_results if not isinstance(r, BaseException)]
        err_cancels = [r for r in cancel_results if isinstance(r, OrderBusinessRuleError)]
        assert len(ok_cancels) == 1 and len(err_cancels) == 3
        async with session_factory() as session:
            refund_rows = (
                await session.execute(select(Refund).where(Refund.order_id == ord_cancel))
            ).scalars().all()
            assert len(refund_rows) == 1

        # 2. 4 concurrent create_complaint -> 1 succeeds, 3 raise DuplicateOpenComplaintError w/ same ticket_id.
        comp_results = await asyncio.gather(
            *[
                complaint_repo.create_complaint(
                    order_id=ord_comp,
                    customer_id=cust_a,
                    issue_type="damaged_item",
                    description="Screen cracked on arrival",
                )
                for _ in range(4)
            ],
            return_exceptions=True,
        )
        ok_comps = [r for r in comp_results if not isinstance(r, BaseException)]
        dup_comps = [r for r in comp_results if isinstance(r, DuplicateOpenComplaintError)]
        assert len(ok_comps) == 1 and len(dup_comps) == 3
        created_ticket = ok_comps[0].ticket_id
        assert all(err.ticket_id == created_ticket for err in dup_comps)

        # 3. 3 concurrent escalate_refund -> 1 succeeds, 2 raise RefundBusinessRuleError.
        esc_results = await asyncio.gather(
            *[
                refund_repo.escalate_refund(customer_id=cust_a, refund_id=ref_id, reason="SLA missed")
                for _ in range(3)
            ],
            return_exceptions=True,
        )
        ok_esc = [r for r in esc_results if not isinstance(r, BaseException)]
        err_esc = [r for r in esc_results if isinstance(r, RefundBusinessRuleError)]
        assert len(ok_esc) == 1 and len(err_esc) == 2

        # 4. Cross-customer IDOR isolation (Customer B accessing Customer A's rows).
        assert await complaint_repo.get_by_ticket_id(created_ticket, cust_b) is None
        assert await refund_repo.get_by_refund_id(ref_id, cust_b) is None
        assert await refund_repo.get_by_order_id(ord_ref, cust_b) is None

        with pytest.raises(OrderNotFoundError):
            await order_repo.cancel_order(ord_comp, cust_b)
        with pytest.raises(OrderNotFoundError):
            await order_repo.request_return(ord_comp, cust_b)
        with pytest.raises(ComplaintOrderNotFoundError):
            await complaint_repo.create_complaint(
                order_id=ord_comp,
                customer_id=cust_b,
                issue_type="wrong_item",
                description="IDOR attempt",
            )
        with pytest.raises(RefundNotFoundError):
            await refund_repo.escalate_refund(customer_id=cust_b, refund_id=ref_id, reason="IDOR")

        track_idor = await order_agent.execute(
            AgentInput(
                session_id=f"m32-idor-{uuid4().hex}",
                turn_id=1,
                intent="order",
                sub_action="track",
                user_transcript=f"Track {ord_comp}",
                extracted_entities=ExtractedEntities(order_id=ord_comp),
                auth_context=AuthContext(
                    is_authenticated=True,
                    auth_stage="verified",
                    auth_method="otp_verified",
                    customer_id=cust_b,
                    authenticated_at=now,
                    auth_expires_at=now + timedelta(minutes=15),
                ),
                conversation_context=ConversationContextSnapshot(),
            )
        )
        assert track_idor.status == "not_found"
    finally:
        async with session_factory() as session:
            async with session.begin():
                await session.execute(
                    delete(Complaint).where(Complaint.order_id.in_([ord_cancel, ord_comp, ord_ref]))
                )
                await session.execute(
                    delete(Refund).where(Refund.order_id.in_([ord_cancel, ord_comp, ord_ref]))
                )
                await session.execute(
                    delete(Order).where(Order.order_id.in_([ord_cancel, ord_comp, ord_ref]))
                )
        await engine.dispose()


# ---------------------------------------------------------------------------
# Domain 6 — Benchmark Reporting Redaction & ReDoS (M32-SEC-05)
# ---------------------------------------------------------------------------


def test_m32_sec05_reporting_redaction_closes_p9r5_l1_l2_l3_and_truncation_sweep() -> None:
    # M30-P9R5-L3: unclosed [REDACTED after Basic
    l3_in = "Basic [REDACTEDsecret123"
    l3_out = sanitize_benchmark_text(l3_in)
    assert "REDACTEDsecret123" not in l3_out
    assert_report_safe({"msg": l3_out})
    with pytest.raises(ReportSafetyError):
        assert_report_safe({"msg": l3_in})

    # M30-P9R5-L1: clean [REDACTED] followed by }] or ];
    l1_json = '[{"api_key": [REDACTED]}]'
    l1_semi = "api_key=[REDACTED]; status=ok"
    assert sanitize_benchmark_text(l1_json) == l1_json
    assert sanitize_benchmark_text(l1_semi) == l1_semi
    assert_report_safe({"a": l1_json, "b": l1_semi})

    # M30-P9R5-L2: adjacent header label preserved after Authorization: [REDACTED]
    l2_adj = "Authorization: [REDACTED] X-API-Key: [REDACTED]"
    assert sanitize_benchmark_text(l2_adj) == l2_adj
    assert_report_safe({"msg": l2_adj})

    # Dangling truncation sweep across max_chars 4..64 for quoted JSON and auth header.
    for sample in (
        'prefix {"api_key": "supersecret123"}',
        'prefix Authorization: "Bearer supersecret123"',
    ):
        for m in range(4, 65):
            out = sanitize_benchmark_text(sample, max_chars=m)
            assert "supersecret" not in out
            assert_report_safe({"msg": out})

    # Linear ReDoS bound on 50k hostile input.
    hostile = "Basic [REDACTED" + ("A" * 50_000) + " "
    t0 = time.perf_counter()
    out_hostile = sanitize_benchmark_text(hostile)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25
    assert "AAAA" not in out_hostile


# ---------------------------------------------------------------------------
# Wave 4 — Consolidated Gate 1-3 Remediation Tests
# ---------------------------------------------------------------------------


def test_m32_w4_logging_and_reporting_hardening_m2_m3_l2_l3() -> None:
    # M32-G1-M2 & M32-G3-L2: extended free-form redaction, quoted/unclosed, multi-token, spaced OTP, exc_info
    cases = [
        ("GET /api?token=tok_secret_123", "tok_secret_123"),
        ("secret=sec_val_123", "sec_val_123"),
        ("otp_secret_key=osk_val_123", "osk_val_123"),
        ("refresh_token=rt_val_123", "rt_val_123"),
        ('{"api_key": "json_ak_123", "x-api-key": "json_xak_123"}', "json_ak_123"),
        ('{"api_key": "json_ak_123", "x-api-key": "json_xak_123"}', "json_xak_123"),
        ("{'password': 'dict_pw_123'}", "dict_pw_123"),
        ('Authorization: "unclosed_auth_secret', "unclosed_auth_secret"),
        ("Bearer 'unclosed_bearer_secret", "unclosed_bearer_secret"),
        ("Authorization: AWS4-HMAC-SHA256 Credential=AKIA123456/us, Signature=deadbeef", "AKIA123456"),
        ("Authorization: AWS4-HMAC-SHA256 Credential=AKIA123456/us, Signature=deadbeef", "deadbeef"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Proxy-Authorization: Bearer proxy_tok_123", "proxy_tok_123"),
        ("x-api-key: xak_val_123", "xak_val_123"),
        ("x-goog-api-key: goog_val_123", "goog_val_123"),
        ("api-subscription-key: sub_val_123", "sub_val_123"),
        ("sk_live_abcdefgh12345", "sk_live_abcdefgh12345"),
        ("ghp_abcdefgh12345", "ghp_abcdefgh12345"),
        ("gho_abcdefgh12345", "gho_abcdefgh12345"),
        ("github_pat_abcdefgh12345", "github_pat_abcdefgh12345"),
        ("access_token=at_val_123", "at_val_123"),
        ("client_secret=cs_val_123", "cs_val_123"),
        ("secret_key=sk_val_123", "sk_val_123"),
        ("otp is 12 34 56", "12 34 56"),
    ]
    for raw, secret in cases:
        out = sanitize_log_text(raw)
        assert secret not in out, f"Secret leaked in log: {secret!r} -> {out!r}"
    assert sanitize_log_text("Authorization: Bearer [REDACTED]") == "Authorization: Bearer [REDACTED]"
    assert "2027-01-02" in sanitize_log_text("otp 2027-01-02")

    # JsonFormatter exc_info + new sensitive keys
    try:
        raise RuntimeError("boom Authorization: Bearer exc_secret_987654")
    except RuntimeError:
        import sys
        rec = logging.LogRecord("m32", logging.ERROR, __file__, 1, "err", (), sys.exc_info())
    rec.data = {
        "auth_token": "at",
        "refresh_token": "rt",
        "id_token": "it",
        "api-key": "ak",
    }
    parsed = json.loads(JsonFormatter().format(rec))
    assert "exc_secret_987654" not in parsed["exception"]
    for key in ("auth_token", "refresh_token", "id_token", "api-key"):
        assert parsed["data"][key] == "[REDACTED]"

    # M32-G1-M3 & M32-G3-L3: [REDACTED_OTP] collapsing, mid-scheme truncation sweeps, 8k ReDoS, bare [REDACTED]]
    from app.benchmark.reporting import _DANGLING_TRUNC_SECRET_LABEL_RE

    for s in ("Basic [REDACTED_OTP]", "prefix Bearer [REDACTED_OTP] ok"):
        out = sanitize_benchmark_text(s)
        assert "[REDACTED]]" not in out
        assert_report_safe({"msg": out})

    for sample in (
        "prefix xxxxxxxxxxxxxxxxxx Authorization: Bearer [REDACTED]",
        "error: Authorization: Bearer [REDACTED] ok",
        "error: proxy-authorization: Digest [REDACTED]",
        "prefix xxxxx Authorization: Bearer [REDACTED]",
    ):
        for m in range(4, 66):
            out = sanitize_benchmark_text(sample, max_chars=m)
            assert_report_safe({"msg": out})

    t0 = time.perf_counter()
    _DANGLING_TRUNC_SECRET_LABEL_RE.search(" " * 8000 + "x")
    assert time.perf_counter() - t0 < 0.05

    for bad in (
        "api_key=[REDACTED]]",
        "Authorization: [REDACTED]]",
        "Token [REDACTEDsecret123",
        "Digest [REDACTEDsecret123",
    ):
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"msg": bad})

    adj = "Authorization: [REDACTED] Authorization: [REDACTED]"
    assert sanitize_benchmark_text(adj) == adj

    t1 = time.perf_counter()
    assert_report_safe({"msg": "Authorization: [REDACTED] " + ("x" * 50_000)})
    assert time.perf_counter() - t1 < 0.5


@pytest.mark.asyncio
async def test_m32_w4_sec01_atomicity_spy_decoy_forced_true_and_mock_otp_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # M32-G3-L1: single-command Lua eval atomicity (zero direct incr/expire)
    settings = _make_settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60, key_prefix=f"test:m32spy:{uuid4().hex}:")
    mobile_hmac = f"hmac-{uuid4().hex}"
    eval_calls = 0
    incr_calls = 0
    expire_calls = 0
    real_eval = redis_client.eval
    real_incr = redis_client.incr
    real_expire = redis_client.expire

    async def _spy_eval(*args: Any, **kwargs: Any) -> Any:
        nonlocal eval_calls
        eval_calls += 1
        return await real_eval(*args, **kwargs)

    async def _spy_incr(*args: Any, **kwargs: Any) -> Any:
        nonlocal incr_calls
        incr_calls += 1
        return await real_incr(*args, **kwargs)

    async def _spy_expire(*args: Any, **kwargs: Any) -> Any:
        nonlocal expire_calls
        expire_calls += 1
        return await real_expire(*args, **kwargs)

    redis_client.eval = _spy_eval  # type: ignore[method-assign]
    redis_client.incr = _spy_incr  # type: ignore[method-assign]
    redis_client.expire = _spy_expire  # type: ignore[method-assign]
    try:
        await store.check_and_increment_otp_send(mobile_hmac, max_sends=3, window_seconds=60)
        await store.record_otp_failure(mobile_hmac, max_failures=3, window_seconds=60)
        assert eval_calls == 2 and incr_calls == 0 and expire_calls == 0
        with pytest.raises(ValueError):
            await store.save_session_cas(SessionState(session_id="s-bool"), expected_version=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            await store.acquire_session_lock("s-bool", ttl_seconds=True)  # type: ignore[arg-type]
    finally:
        redis_client.eval = real_eval  # type: ignore[method-assign]
        redis_client.incr = real_incr  # type: ignore[method-assign]
        redis_client.expire = real_expire  # type: ignore[method-assign]
        await redis_client.delete(store._otp_send_rl_key(mobile_hmac), store._otp_fail_rl_key(mobile_hmac))
        await close_redis_client(redis_client)

    # M32-G3-L2: decoy challenge fails closed even if verify_otp_hash is forced True
    monkeypatch.setattr(auth_agent_mod, "verify_otp_hash", lambda *a, **kw: True)
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    try:
        agent = AuthAgent(CustomerRepository(session_factory), otp_delivery=MockOTPDeliveryService(), otp_secret_key=settings.otp_secret_key)
        salt, decoy_hash = generate_decoy_challenge_hash(settings.otp_secret_key)
        now = datetime.now(timezone.utc)
        out = await agent.verify_typed_otp(
            session_id=f"m32-decoy-force-{uuid4().hex}",
            otp_code="123456",
            auth_context=AuthContext(
                is_authenticated=False,
                auth_stage="otp_pending",
                auth_method="none",
                mobile_number_masked="******0000",
                otp_challenge=OTPChallengeSnapshot(
                    pending_customer_id=None,
                    pending_customer_name=None,
                    pending_mobile_masked="******0000",
                    mobile_hmac=hash_mobile_for_rate_limit("9999990002", settings.otp_secret_key),
                    otp_hash=decoy_hash,
                    otp_salt=salt,
                    is_decoy=True,
                    expires_at=now + timedelta(minutes=3),
                    sent_at=now,
                    verify_attempts=0,
                    resend_count=0,
                ),
            ),
            now=now,
        )
        assert out.status == "otp_required"
        assert out.context_updates is not None and out.context_updates.auth_update is not None
        assert out.context_updates.auth_update.is_authenticated is False

        # Isolate not challenge.is_decoy independently of pending_customer_id is None
        out_decoy_cid = await agent.verify_typed_otp(
            session_id=f"m32-decoy-cid-{uuid4().hex}",
            otp_code="123456",
            auth_context=AuthContext(
                is_authenticated=False,
                auth_stage="otp_pending",
                auth_method="none",
                mobile_number_masked="******0000",
                otp_challenge=OTPChallengeSnapshot(
                    pending_customer_id=1,
                    pending_customer_name="Decoy Test",
                    pending_mobile_masked="******0000",
                    mobile_hmac=hash_mobile_for_rate_limit("9999990003", settings.otp_secret_key),
                    otp_hash=decoy_hash,
                    otp_salt=salt,
                    is_decoy=True,
                    expires_at=now + timedelta(minutes=3),
                    sent_at=now,
                    verify_attempts=0,
                    resend_count=0,
                ),
            ),
            now=now,
        )
        assert out_decoy_cid.status == "otp_required"
        assert out_decoy_cid.context_updates is not None and out_decoy_cid.context_updates.auth_update is not None
        assert out_decoy_cid.context_updates.auth_update.is_authenticated is False
    finally:
        await engine.dispose()

    # MockOTPDeliveryService negative/bool bounds & in-place update recency refresh
    for bad_cap in (-1, True, False):
        with pytest.raises(ValueError):
            MockOTPDeliveryService(max_entries=bad_cap)  # type: ignore[arg-type]
    svc = MockOTPDeliveryService(max_entries=2)
    await svc.send_otp(session_id="a", mobile_number="9876543210", otp_code="111111", ttl_seconds=60)
    await svc.send_otp(session_id="b", mobile_number="9876543211", otp_code="222222", ttl_seconds=60)
    await svc.send_otp(session_id="a", mobile_number="9876543210", otp_code="333333", ttl_seconds=60)
    await svc.send_otp(session_id="c", mobile_number="9876543212", otp_code="444444", ttl_seconds=60)
    assert list(svc._store.keys()) == ["a", "c"]
    assert svc.get_dev_otp("a") == "333333"


@pytest.mark.asyncio
async def test_m32_w4_conc01_repeated_cancel_all_remaining_sites() -> None:
    settings = _make_settings()

    # 1. acquire_session_lock: double/triple raw cancel while blocked in release_session_lock + acquired=False skip
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60, key_prefix=f"test:m32w4:{uuid4().hex}:")
    sid = f"m32-acq2-{uuid4().hex}"
    lock_key = store.lock_key_for(sid)
    set_done = asyncio.Event()
    allow_set_return = asyncio.Event()
    rel_started = asyncio.Event()
    rel_go = asyncio.Event()
    real_set = redis_client.set
    real_eval = redis_client.eval

    async def _set_hook(name: str, val: Any, *a: Any, **kw: Any) -> Any:
        r = await real_set(name, val, *a, **kw)
        if name == lock_key:
            set_done.set()
            await allow_set_return.wait()
        return r

    async def _eval_hook(script: str, nkeys: int, *args: Any) -> Any:
        if args and args[0] == lock_key:
            rel_started.set()
            await rel_go.wait()
        return await real_eval(script, nkeys, *args)

    redis_client.set = _set_hook  # type: ignore[method-assign]
    redis_client.eval = _eval_hook  # type: ignore[method-assign]
    try:
        t = asyncio.create_task(store.acquire_session_lock(sid, ttl_seconds=30, wait_timeout=1.0))
        await asyncio.wait_for(set_done.wait(), timeout=2.0)
        t.cancel()
        allow_set_return.set()
        await asyncio.wait_for(rel_started.wait(), timeout=2.0)
        t.cancel()
        await asyncio.sleep(0)
        assert not t.done()
        t.cancel()
        await asyncio.sleep(0)
        assert not t.done()
        rel_go.set()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert await redis_client.exists(lock_key) == 0

        # acquired=False path skips redundant EVAL when set_task completes with False as cancel fires.
        eval_count = {"n": 0}
        t_false_ref: list[asyncio.Task[str]] = []

        async def _eval_counter(script: str, nkeys: int, *args: Any) -> Any:
            eval_count["n"] += 1
            return await real_eval(script, nkeys, *args)

        async def _set_false_cancel(name: str, val: Any, *a: Any, **kw: Any) -> Any:
            _ = (name, val, a, kw)
            if t_false_ref:
                t_false_ref[0].cancel()
            return False

        redis_client.eval = _eval_counter  # type: ignore[method-assign]
        redis_client.set = _set_false_cancel  # type: ignore[method-assign]
        t_false = asyncio.create_task(store.acquire_session_lock(sid, ttl_seconds=30, wait_timeout=1.0))
        t_false_ref.append(t_false)
        with pytest.raises(asyncio.CancelledError):
            await t_false
        assert eval_count["n"] == 0
    finally:
        redis_client.set = real_set  # type: ignore[method-assign]
        redis_client.eval = real_eval  # type: ignore[method-assign]
        await redis_client.delete(lock_key)
        await close_redis_client(redis_client)

    # 2. OrchestratorGraph.run_streaming_turn_commit Phase 1 double raw cancel
    cls_started = asyncio.Event()
    cls_cancelling = asyncio.Event()
    cls_release = asyncio.Event()
    cls_cleanup_done = {"ok": False}

    class _SlowCancelClassifier(IntentClassifier):
        async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
            _ = (transcript, session_state)
            cls_started.set()
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                cls_cancelling.set()
                await cls_release.wait()
                cls_cleanup_done["ok"] = True
                raise
            raise AssertionError("unreachable")

    redis_client2 = create_redis_client(settings.redis_url)
    store2 = RedisSessionStore(redis_client2, ttl_seconds=60, key_prefix=f"test:m32p1:{uuid4().hex}:")
    sid2 = f"m32-p1-{uuid4().hex}"
    try:
        await store2.create_session(session_id=sid2)
        g = OrchestratorGraph(session_store=store2, classifier=_SlowCancelClassifier(), settings=settings)
        tok = TurnCancellationToken(generation_id=1)
        gtask = asyncio.create_task(g.run_streaming_turn_commit(sid2, "hi", cancel_token=tok))
        await asyncio.wait_for(cls_started.wait(), timeout=2.0)
        gtask.cancel()
        await asyncio.wait_for(cls_cancelling.wait(), timeout=2.0)
        gtask.cancel()
        await asyncio.sleep(0)
        assert not gtask.done()
        cls_release.set()
        with pytest.raises(asyncio.CancelledError):
            await gtask
        assert cls_cleanup_done["ok"] is True
    finally:
        await store2.delete_session(sid2)
        await close_redis_client(redis_client2)

    # 3. StreamingSession _close_stt_session_safely, cleanup(), and run_connection() double raw cancel
    stt_closing = asyncio.Event()
    stt_release = asyncio.Event()
    stt_closed = {"ok": False}

    class _SlowSTTSession:
        async def close(self) -> None:
            stt_closing.set()
            await stt_release.wait()
            stt_closed["ok"] = True

    sm = StreamingSessionManager(
        session_store=_FakeStubStore("s-sm"),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    )
    sess = sm.create_session(session_id="s-sm", websocket=_FakeWS())
    ctask = asyncio.create_task(sess._close_stt_session_safely(_SlowSTTSession()))  # type: ignore[arg-type]
    await asyncio.wait_for(stt_closing.wait(), timeout=2.0)
    ctask.cancel()
    await asyncio.sleep(0)
    assert not ctask.done()
    ctask.cancel()
    await asyncio.sleep(0)
    assert not ctask.done()
    stt_release.set()
    with pytest.raises(asyncio.CancelledError):
        await ctask
    assert stt_closed["ok"] is True

    # cleanup() double raw cancel
    cb_started = asyncio.Event()
    cb_release = asyncio.Event()
    cb_done = {"ok": False}

    async def _slow_cb() -> None:
        cb_started.set()
        await cb_release.wait()
        cb_done["ok"] = True

    sess2 = sm.create_session(session_id="s-sm2", websocket=_FakeWS())
    t_cb = TurnCancellationToken(generation_id=1)
    t_cb.register_cleanup(_slow_cb)
    sess2._pending_response_cleanup_tokens.append(t_cb)
    clean_task = asyncio.create_task(sess2.cleanup(reason="double_cancel"))
    await asyncio.wait_for(cb_started.wait(), timeout=2.0)
    clean_task.cancel()
    await asyncio.sleep(0)
    assert not clean_task.done()
    clean_task.cancel()
    await asyncio.sleep(0)
    assert not clean_task.done()
    cb_release.set()
    with pytest.raises(asyncio.CancelledError):
        await clean_task
    assert cb_done["ok"] is True

    # run_connection() double raw cancel while draining receive_task
    recv_started = asyncio.Event()
    recv_cancelling = asyncio.Event()
    recv_release = asyncio.Event()
    recv_cleanup_done = {"ok": False}

    class _SlowCancelWS(_FakeWS):
        async def receive(self) -> dict[str, Any]:
            recv_started.set()
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                recv_cancelling.set()
                await recv_release.wait()
                recv_cleanup_done["ok"] = True
                raise
            return {"type": "websocket.disconnect"}

    ws_rc = _SlowCancelWS()
    sess3 = sm.create_session(session_id="s-sm3", websocket=ws_rc)
    rc_task = asyncio.create_task(sm.run_connection(sess3, ws_rc))
    await asyncio.wait_for(recv_started.wait(), timeout=2.0)
    rc_task.cancel()
    await asyncio.wait_for(recv_cancelling.wait(), timeout=2.0)
    rc_task.cancel()
    await asyncio.sleep(0)
    assert not rc_task.done()
    recv_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rc_task
    assert recv_cleanup_done["ok"] is True
    await sess3.cleanup(reason="rc_done")

    # 4. coordinator _run_tts_consumer finally double raw cancel
    from app.services.streaming.llm.coordinator import _TTSTurnState
    from app.services.streaming.tts.router import TTSRouteDecision

    tts_events_started = asyncio.Event()
    tts_close_started = asyncio.Event()
    tts_close_release = asyncio.Event()
    tts_close_done = {"ok": False}

    class _SlowCloseTTSSession(_FakeTTSSession):
        def events(self) -> AsyncIterator[Any]:
            async def _ev():
                tts_events_started.set()
                await self._done.wait()
                if False:
                    yield None

            return _ev()

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            tts_close_started.set()
            await tts_close_release.wait()
            tts_close_done["ok"] = True
            self._closed_flag["closed"] = True
            self._done.set()

        async def close(self) -> None:
            await self.cancel("close")

    class _SlowCloseTTSProvider(_FakeTTSProvider):
        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _SlowCloseTTSSession(self._caps, self._closed_flag)

    tts_flag = {"closed": False}
    prov = _SlowCloseTTSProvider(tts_flag)
    route = TTSRouteDecision(
        provider_name="mock",
        provider=prov,
        capabilities=prov.capabilities,
        codec=CODEC_PCM_S16LE_24K,
        codec_name="pcm_s16le_24k",
        sample_rate=24000,
        voice_id="EXAVITQu4vr4xnSDxMaL",
        emit_alignment=False,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_FakeOutcomeOrchestrator("s-tts"),  # type: ignore[arg-type]
        settings=_make_settings(streaming_tts_enabled=True, tts_provider="mock"),
    )
    sess4 = StreamingSessionManager(
        session_store=_FakeStubStore("s-tts"),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    ).create_session(session_id="s-tts", websocket=_FakeWS())
    parent_tok = TurnCancellationToken(generation_id=sess4.generation_fence.advance())
    child_tok = parent_tok.create_child()
    cq: asyncio.Queue[Optional[str]] = asyncio.Queue()
    cq.put_nowait("Hello customer order update.")
    stopped_ev = asyncio.Event()
    tts_state = _TTSTurnState(tts_token=child_tok)
    ct = asyncio.create_task(
        coord._run_tts_consumer(
            session=sess4,
            route=route,
            clause_queue=cq,
            tts_stopped_event=stopped_ev,
            parent_token=parent_tok,
            state=tts_state,
            turn_id="t1",
            response_id="r1",
            source_mode="deterministic",
            started_at=time.perf_counter(),
        )
    )
    await asyncio.wait_for(tts_events_started.wait(), timeout=2.0)
    ct.cancel()
    await asyncio.wait_for(tts_close_started.wait(), timeout=2.0)
    ct.cancel()
    await asyncio.sleep(0)
    assert not ct.done()
    tts_close_release.set()
    with pytest.raises(asyncio.CancelledError):
        await ct
    assert tts_close_done["ok"] is True
    assert not parent_tok._children
    await sess4.cleanup(reason="tts_done")

    # 5. coordinator post-LLM tail drain (L1793) double/triple raw cancel
    post_close_started = asyncio.Event()
    post_cancel_started = asyncio.Event()
    post_close_release = asyncio.Event()
    post_close_done = {"ok": False}

    class _PostTTSSession(_FakeTTSSession):
        async def finish_input(self) -> None:
            post_close_started.set()
            await asyncio.sleep(5.0)
            self._done.set()

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            post_cancel_started.set()
            await post_close_release.wait()
            post_close_done["ok"] = True
            self._closed_flag["closed"] = True
            self._done.set()

        async def close(self) -> None:
            await self.cancel("close")

    class _PostTTSProvider(_FakeTTSProvider):
        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _PostTTSSession(self._caps, self._closed_flag)

    class _FastLLM(_DoubleCancelLLMProvider):
        def stream_response(
            self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
        ) -> AsyncIterator[ProviderDelta]:
            _ = (request, cancel_token)

            async def _gen():
                yield ProviderDelta(text="Your order ORD-101 is shipped. ")

            return _gen()

    post_flag = {"closed": False}
    coord_post = StreamingResponseCoordinator(
        orchestrator=_FakeOutcomeOrchestrator("s-post"),  # type: ignore[arg-type]
        llm_provider=_FastLLM(),
        settings=_make_settings(
            streaming_llm_enabled=True,
            streaming_tts_enabled=True,
            tts_provider="mock",
            tts_first_clause_min_chars=8,
            tts_subsequent_clause_min_chars=8,
        ),
    )
    sess5 = StreamingSessionManager(
        session_store=_FakeStubStore("s-post"),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=TTSProviderRouter(
            providers={"mock": _PostTTSProvider(post_flag)},
            default_provider="mock",
            default_codec_name="pcm_s16le_24k",
            default_voice_id="EXAVITQu4vr4xnSDxMaL",
        ),
        response_coordinator=coord_post,
    ).create_session(session_id="s-post", websocket=_FakeWS())
    sess5.start_background_tasks()
    try:
        await sess5.handle_text_message(
            build_json_envelope(
                event_type="session.start",
                session_id="s-post",
                turn_id=None,
                response_id=None,
                generation_id=0,
                seq=1,
                ts_ms=1,
                payload={"response_mode": "llm_stream"},
            )
        )
        from app.services.streaming.stt.events import STTTranscriptHandoff

        tok5 = TurnCancellationToken(generation_id=sess5.generation_fence.advance())
        ho5 = STTTranscriptHandoff(
            session_id="s-post",
            turn_id="t5",
            generation_id=tok5.generation_id,
            provider="mock",
            mode="batch",
            text="Track ORD-101",
            is_valid=True,
            language="en",
            duration_seconds=1.0,
            stt_ms=1.0,
            raw_text="Track ORD-101",
        )
        pt = asyncio.create_task(
            coord_post.handle_transcript_handoff(session=sess5, handoff=ho5, response_id="r5", token=tok5)
        )
        await asyncio.wait_for(post_close_started.wait(), timeout=2.0)
        pt.cancel()
        await asyncio.wait_for(post_cancel_started.wait(), timeout=2.0)
        pt.cancel()
        await asyncio.sleep(0)
        assert not pt.done()
        pt.cancel()
        await asyncio.sleep(0)
        assert not pt.done()
        post_close_release.set()
        with pytest.raises(asyncio.CancelledError):
            await pt
        assert post_close_done["ok"] is True
    finally:
        await sess5.cleanup(reason="post_done")


@pytest.mark.asyncio
async def test_m32_w4_ws_clear_context_same_task_and_nodes_fail_closed() -> None:
    from types import SimpleNamespace
    from app.api.routes.ws_voice import voice_stream_websocket
    from app.core.logging import set_session_id
    from app.orchestrator.nodes import OrchestratorNodes
    from app.services.session_store import SessionVersionConflictError

    # M32-G3-M2: direct async call verifies clear_request_context() on SAME task
    class _DummyWS:
        def __init__(self, app_obj: Any, headers: Optional[dict[str, str]] = None) -> None:
            self.app = app_obj
            self.headers = headers or {}
            self.closed: list[tuple[int, str]] = []

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed.append((code, reason))

    set_session_id("preexisting")
    ws_invalid = _DummyWS(SimpleNamespace(state=SimpleNamespace()))
    await voice_stream_websocket(ws_invalid, "bad$id")  # type: ignore[arg-type]
    assert ws_invalid.closed == [(1008, "Invalid Session ID")]
    assert get_session_id() is None

    class _BoomStore:
        async def get_session(self, session_id: str) -> Any:
            _ = session_id
            raise RuntimeError("boom")

    set_session_id("preexisting2")
    ws_boom = _DummyWS(
        SimpleNamespace(
            state=SimpleNamespace(
                settings=_make_settings(),
                session_store=_BoomStore(),
                active_stream_registry=ActiveStreamRegistry(),
                streaming_session_manager=None,
            )
        ),
        headers={"origin": "http://localhost:5173"},
    )
    with pytest.raises(RuntimeError, match="boom"):
        await voice_stream_websocket(ws_boom, "valid-sid-1")  # type: ignore[arg-type]
    assert get_session_id() is None

    # M32-G3-M3: load_session_node(status="ended") & persist_session_state missing CAS fail-closed
    ended_state = SessionState(session_id="s-ended", status="ended")
    otp_del = MockOTPDeliveryService()
    await otp_del.send_otp(session_id="s-no-cas", mobile_number="9876543210", otp_code="111111", ttl_seconds=60)

    class _EndedStore:
        async def get_session(self, session_id: str) -> Optional[SessionState]:
            _ = session_id
            return ended_state

    nodes = OrchestratorNodes(
        session_store=_EndedStore(),  # type: ignore[arg-type]
        classifier=_PausingClassifier(asyncio.Event(), asyncio.Event()),
        settings=_make_settings(),
        agents={},
        otp_delivery=otp_del,
    )
    with pytest.raises(SessionNotFoundError):
        await nodes.load_session_node({"session_id": "s-ended", "user_transcript": "hi"})
    with pytest.raises(SessionVersionConflictError) as exc_info:
        await nodes.persist_session_state(
            {
                "session_id": "s-no-cas",
                "session_state": SessionState(session_id="s-no-cas"),
                "user_transcript": "hi",
                "response_text": "hello",
            },
            expected_cas_version=None,
        )
    assert exc_info.value.reason == "missing_cas_version"
    assert otp_del.get_dev_otp("s-no-cas") is None


def test_m32_w4_http_409_vs_404_version_conflict_mapping_all_routes() -> None:
    from app.services.session_store import SessionVersionConflictError

    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        app.state.stt_service = _StubSTT()
        app.state.tts_service = _StubTTS()
        sid = client.post("/api/v1/sessions").json()["session_id"]
        orig_run = app.state.orchestrator.run_turn
        orig_ver = app.state.orchestrator.verify_otp_for_session
        orig_res = app.state.orchestrator.resend_otp_for_session
        try:
            for reason, expected_code in (
                ("version_conflict_stale_turn", 409),
                ("session_ended", 404),
            ):
                async def _raise_conflict(*_a: Any, _r: str = reason, **_kw: Any) -> Any:
                    raise SessionVersionConflictError(sid, 0, reason=_r)

                app.state.orchestrator.run_turn = _raise_conflict
                app.state.orchestrator.verify_otp_for_session = _raise_conflict
                app.state.orchestrator.resend_otp_for_session = _raise_conflict

                rv = client.post(
                    f"/api/v1/sessions/{sid}/voice",
                    files={"audio": ("u.wav", b"RIFF0000WAVE", "audio/wav")},
                )
                assert rv.status_code == expected_code, (reason, rv.status_code, rv.text)
                ro = client.post(
                    f"/api/v1/sessions/{sid}/auth/otp/verify",
                    json={"otp": "123456"},
                )
                assert ro.status_code == expected_code, (reason, ro.status_code, ro.text)
                rr = client.post(f"/api/v1/sessions/{sid}/auth/otp/resend")
                assert rr.status_code == expected_code, (reason, rr.status_code, rr.text)
        finally:
            app.state.orchestrator.run_turn = orig_run
            app.state.orchestrator.verify_otp_for_session = orig_ver
            app.state.orchestrator.resend_otp_for_session = orig_res
            client.delete(f"/api/v1/sessions/{sid}")


def test_m32_w4_protocol_error_codes_matrix() -> None:
    samples = array("H", range(8))
    packed = pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=1,
        ts_ms=10,
        payload=memoryview(samples),
    )
    non_contig = memoryview(bytearray(packed))[::2]
    with pytest.raises(ProtocolValidationError) as exc_u:
        unpack_binary_frame(non_contig)
    assert exc_u.value.code == "invalid_frame"
    with pytest.raises(ProtocolValidationError) as exc_v:
        validate_binary_frame_fields(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=1,
            ts_ms=10,
            payload=non_contig,
        )
    assert exc_v.value.code == "invalid_payload"
    with pytest.raises(ProtocolValidationError) as exc_p:
        pack_binary_frame(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=1,
            ts_ms=10,
            payload=non_contig,
        )
    assert exc_p.value.code == "invalid_payload"


@pytest.mark.asyncio
async def test_m32_w4_pg_concurrent_request_return_race() -> None:
    await seed_database()
    settings = _make_settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    order_repo = OrderRepository(session_factory)
    ord_ret = f"ORD-RT{uuid4().hex[:6].upper()}"
    now = datetime.now(timezone.utc)
    try:
        async with session_factory() as session:
            cust_id = (await session.execute(select(Customer.id).order_by(Customer.id).limit(1))).scalar_one()
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    Order(
                        order_id=ord_ret,
                        customer_id=cust_id,
                        item_name="M32 Return Race",
                        item_category="Home",
                        amount=Decimal("599.00"),
                        status="delivered",
                        payment_status="paid",
                        order_date=now - timedelta(days=5),
                        delivered_at=now - timedelta(days=1),
                        return_window_days=7,
                    )
                )
        results = await asyncio.gather(
            *[order_repo.request_return(ord_ret, cust_id) for _ in range(4)],
            return_exceptions=True,
        )
        ok = [r for r in results if not isinstance(r, BaseException)]
        err = [r for r in results if isinstance(r, OrderBusinessRuleError)]
        assert len(ok) == 1 and len(err) == 3
        assert all(e.code == "return_already_requested" for e in err)
        async with session_factory() as session:
            persisted_status = (
                await session.execute(select(Order.status).where(Order.order_id == ord_ret))
            ).scalar_one()
            assert persisted_status == "return_requested"
    finally:
        async with session_factory() as session:
            async with session.begin():
                await session.execute(delete(Order).where(Order.order_id == ord_ret))
        await engine.dispose()


@pytest.mark.asyncio
async def test_m32_w5_auth_node_malformed_entity_and_nodes_session_ended_and_ttl_bools() -> None:
    from app.orchestrator.nodes import OrchestratorNodes
    from app.services.session_store import SessionNotFoundError, SessionVersionConflictError

    settings = _make_settings(otp_max_failures_per_window=2, otp_max_sends_per_window=1)

    # M32-G1R2-L2: ttl_seconds=True/bool/<=0 rejected on RedisSessionStore & MockOTPDeliveryService
    redis_client = create_redis_client(settings.redis_url)
    try:
        for bad_ttl in (True, False, 0, -5, "10"):
            with pytest.raises(ValueError):
                RedisSessionStore(redis_client, ttl_seconds=bad_ttl)  # type: ignore[arg-type]
        mock_otp = MockOTPDeliveryService()
        for bad_ttl in (True, False, 0, -5):
            with pytest.raises(ValueError):
                await mock_otp.send_otp(
                    session_id="s-ttl",
                    mobile_number="9876543210",
                    otp_code="123456",
                    ttl_seconds=bad_ttl,  # type: ignore[arg-type]
                )
    finally:
        await close_redis_client(redis_client)

    # M32-G1R2-M1 + M32-G3R2-L1: malformed entity "98765" with valid transcript "9876543210"
    # must NOT bypass cross-session failure lockout (and must clear dev OTP) or send throttle.
    class _LockStore:
        def __init__(self, *, locked: bool, allow_send: bool) -> None:
            self.locked = locked
            self.allow_send = allow_send
            self.lock_checks: list[str] = []
            self.send_checks: list[str] = []

        async def is_otp_failure_locked(self, mobile_hmac: str, *, max_failures: int) -> bool:
            _ = max_failures
            self.lock_checks.append(mobile_hmac)
            return self.locked

        async def check_and_increment_otp_send(
            self, mobile_hmac: str, *, max_sends: int, window_seconds: int
        ) -> tuple[bool, int]:
            _ = (max_sends, window_seconds)
            self.send_checks.append(mobile_hmac)
            return self.allow_send, 2

    class _SpyOTP(MockOTPDeliveryService):
        def __init__(self) -> None:
            super().__init__()
            self.cleared: list[str] = []

        def clear_dev_otp(self, session_id: str) -> None:
            self.cleared.append(session_id)
            super().clear_dev_otp(session_id)

    expected_hmac = hash_mobile_for_rate_limit("9876543210", settings.effective_otp_secret_key())
    cls = IntentClassification(
        intent="auth",
        sub_action="request_otp",
        confidence=0.95,
        entities=ExtractedEntities(mobile_number="98765"),
    )

    # Lockout branch
    spy_otp = _SpyOTP()
    lock_store = _LockStore(locked=True, allow_send=True)
    nodes_lock = OrchestratorNodes(
        session_store=lock_store,  # type: ignore[arg-type]
        classifier=None,  # type: ignore[arg-type]
        agents={},
        settings=settings,
        otp_delivery=spy_otp,
    )
    st_lock = SessionState(session_id="sid-lock-w5")
    out_lock = await nodes_lock.auth_agent_node(
        {"session_state": st_lock, "classification": cls, "user_transcript": "9876543210"}  # type: ignore[typeddict-item]
    )
    assert lock_store.lock_checks == [expected_hmac]
    assert out_lock["error"].code == "auth_locked"
    assert st_lock.auth.auth_stage == "locked"
    assert spy_otp.cleared == ["sid-lock-w5"]

    # Send throttle branch
    throttle_store = _LockStore(locked=False, allow_send=False)
    nodes_throttle = OrchestratorNodes(
        session_store=throttle_store,  # type: ignore[arg-type]
        classifier=None,  # type: ignore[arg-type]
        agents={},
        settings=settings,
        otp_delivery=spy_otp,
    )
    st_thr = SessionState(session_id="sid-thr-w5")
    out_thr = await nodes_throttle.auth_agent_node(
        {"session_state": st_thr, "classification": cls, "user_transcript": "9876543210"}  # type: ignore[typeddict-item]
    )
    assert throttle_store.send_checks == [expected_hmac]
    assert out_thr["error"].code == "otp_rate_limited"

    # M32-G3R2-L1: persist_session_state with expected_cas_version=None + session_ended -> SessionNotFoundError + clear_dev_otp
    class _EndedCasStore:
        async def save_session_cas(self, state: SessionState, *, expected_version: int) -> SessionState:
            raise SessionVersionConflictError(state.session_id, expected_version, reason="session_ended")

    spy_otp2 = _SpyOTP()
    nodes_cas = OrchestratorNodes(
        session_store=_EndedCasStore(),  # type: ignore[arg-type]
        classifier=None,  # type: ignore[arg-type]
        agents={},
        settings=settings,
        otp_delivery=spy_otp2,
    )
    st_end = SessionState(session_id="sid-ended-w5", state_version=3)
    with pytest.raises(SessionNotFoundError):
        await nodes_cas.persist_session_state(
            {
                "session_id": "sid-ended-w5",
                "session_state": st_end,
                "loaded_state_version": 3,
                "user_transcript": "hi",
                "response_text": "bye",
                "intent": "clarify",
                "agent_name": "orchestrator",
                "status": "success",
            },  # type: ignore[typeddict-item]
        )
    assert spy_otp2.cleared == ["sid-ended-w5"]


@pytest.mark.asyncio
async def test_m32_w5_logging_and_reporting_redaction_round2_and_perf() -> None:
    from app.core.logging import sanitize_log_payload, sanitize_log_text
    from app.benchmark.reporting import ReportSafetyError, assert_report_safe, sanitize_benchmark_text

    secret_cases: list[tuple[str, str]] = [
        ("Authorization: Bearer [REDACTED] supersecret", "supersecret"),
        ("Authorization: Basic [REDACTED] supersecret", "supersecret"),
        ("Authorization: [REDACTED] secret123", "secret123"),
        ('Authorization: Bearer "sec1" "sec2"', "sec2"),
        ('Authorization: Digest username="u", realm="r", response="deadbeef"', "deadbeef"),
        ("Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Token abc12345", "abc12345"),
        ('Digest username="u", realm="r", response="deadbeef"', "deadbeef"),
        ('Authorization: Bearer "[REDACTED]"leaked', "leaked"),
        ("Authorization: Bearer [REDACTED]leaked", "leaked"),
        ('x-api-key: "abc"def', "def"),
        ("token='abc'def", "def"),
        ('api_key="my\\"secret"', "secret"),
        ('token="my \\"sec ret\\""', "ret"),
        ('otp="123456"', "123456"),
        ("otp_code=123456", "123456"),
        ("one-time password is 123456", "123456"),
        ("OTP: 123   456", "456"),
        ("groq_api_key=my_secret_value_here", "my_secret_value_here"),
        ("refresh_token=supersecret123", "supersecret123"),
        ("auth_token=supersecret123", "supersecret123"),
        ("id_token=supersecret123", "supersecret123"),
        ("credential=supersecret123", "supersecret123"),
        ("signature=supersecret123", "supersecret123"),
        ("otp_secret_key=my_super_secret_key_1234", "my_super_secret_key_1234"),
        ("twilio_auth_token=supersecret123", "supersecret123"),
        ("passwd=supersecret123", "supersecret123"),
        ("key=Bearer secret_abcdef", "secret_abcdef"),
        ("token=Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ]
    for raw, leaked in secret_cases:
        log_out = sanitize_log_text(raw)
        if not raw.startswith("key="):
            assert leaked not in log_out, f"log leaked {leaked!r} from {raw!r} -> {log_out!r}"
        else:
            # Logging intentionally preserves bare `key=` prose; Bearer value itself is redacted.
            assert leaked not in log_out, f"log leaked {leaked!r} from {raw!r} -> {log_out!r}"
        bmk_out = sanitize_benchmark_text(raw, max_chars=None)
        assert leaked not in bmk_out, f"bmk leaked {leaked!r} from {raw!r} -> {bmk_out!r}"
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"msg": raw})

    # Structured payload: dict keys, *_api_key suffixes, sets, and arbitrary exception objects
    payload = sanitize_log_payload(
        {
            "Authorization: Bearer gsk_123456789": "ok",
            "custom_api_key": "abc",
            "err": ValueError("Authorization: Bearer sec99999"),
            "bag": {"token=abc12345"},
        }
    )
    rendered = str(payload)
    for forbidden in ("gsk_123456789", "sec99999", "abc12345"):
        assert forbidden not in rendered
    assert payload["custom_api_key"] == "[REDACTED]"

    # 3-layer chained scheme truncation at max_chars=34
    assert sanitize_benchmark_text("prefix Authorization: Bearer Basic [REDACTED]", max_chars=34) == "prefix..."

    # Prose & format preservation
    assert sanitize_log_text("Authorization: Bearer [REDACTED]") == "Authorization: Bearer [REDACTED]"
    assert sanitize_log_text("Basic clean") == "Basic clean"
    assert sanitize_log_text("error: Authorization: Bearer [REDACTED] ok") == "error: Authorization: Bearer [REDACTED] ok"
    assert sanitize_benchmark_text("Authorization: [REDACTED] clean message", max_chars=None) == "Authorization: [REDACTED] clean message"
    assert sanitize_log_text("Order ORD-123456 on 2027-01-02") == "Order ORD-123456 on 2027-01-02"

    # Linear-time 50k hostile inputs (< 0.5s each)
    for fn in (
        lambda: sanitize_log_text("Authorization: " + " " * 50_000),
        lambda: sanitize_log_text("api_key=" + '"' * 50_000),
        lambda: sanitize_log_text("Authorization: Digest " + "a=b, " * 5_000),
        lambda: sanitize_benchmark_text("Authorization: Digest " + "a=b, " * 5_000, max_chars=None),
        lambda: assert_report_safe({"m": "Authorization: [REDACTED] " + "x" * 50_000}),
    ):
        t0 = time.perf_counter()
        fn()
        assert (time.perf_counter() - t0) < 0.5


@pytest.mark.asyncio
async def test_m32_w5_coordinator_fallback_cancel_and_stt_timeout_retriever() -> None:
    import gc
    from app.services.streaming.stt.events import STTTranscriptHandoff

    # 1. Sarvam & Groq close() when cancelled task exceeds 1.0s timeout and later raises RuntimeError -> zero loop_errors
    loop = asyncio.get_running_loop()
    prev_handler = loop.get_exception_handler()
    loop_errors: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _lp, ctx: loop_errors.append(ctx))
    try:
        release_stuck = asyncio.Event()

        async def _stuck_then_boom() -> None:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                await release_stuck.wait()
                raise RuntimeError("late stt boom")

        sarvam_sess = SarvamSaarasStreamingProvider(api_key="test-key-12345").create_session(
            STTSessionConfig(session_id="s-st", turn_id="t1", generation_id=1, language="en-IN", sample_rate=16000)
        )
        sarvam_sess._recv_task = asyncio.create_task(_stuck_then_boom())  # type: ignore[attr-defined]
        await asyncio.sleep(0)
        await sarvam_sess.close()

        groq_sess = GroqWhisperBatchSTTProvider(groq_service=object()).create_session(  # type: ignore[arg-type]
            STTSessionConfig(session_id="s-gr", turn_id="t1", generation_id=1, language="en", sample_rate=16000)
        )
        groq_sess._transcribe_task = asyncio.create_task(_stuck_then_boom())  # type: ignore[attr-defined]
        await asyncio.sleep(0)
        await groq_sess.close()

        release_stuck.set()
        await asyncio.sleep(0.05)
        gc.collect()
        await asyncio.sleep(0)
        assert loop_errors == []
    finally:
        loop.set_exception_handler(prev_handler)

    # 2. Coordinator Case A fallback gather raw Task.cancel() drains tts_consumer_task under drain_tasks_shielded
    tts_cancel_started = asyncio.Event()
    tts_cancel_release = asyncio.Event()
    tts_cancel_done = {"ok": False}

    class _FallbackTTSSession(_FakeTTSSession):
        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            tts_cancel_started.set()
            await tts_cancel_release.wait()
            tts_cancel_done["ok"] = True
            self._closed_flag["closed"] = True
            self._done.set()

        async def close(self) -> None:
            await self.cancel("close")

    class _FallbackTTSProvider(_FakeTTSProvider):
        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _FallbackTTSSession(self._caps, self._closed_flag)

    class _FailingAfterChunkLLM(_DoubleCancelLLMProvider):
        def stream_response(
            self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
        ) -> AsyncIterator[ProviderDelta]:
            _ = (request, cancel_token)

            async def _gen():
                yield ProviderDelta(text="Hello customer order update. ")
                raise RuntimeError("mid-stream llm failure")

            return _gen()

    fb_flag = {"closed": False}
    coord_fb = StreamingResponseCoordinator(
        orchestrator=_FakeOutcomeOrchestrator("s-fb"),  # type: ignore[arg-type]
        llm_provider=_FailingAfterChunkLLM(),
        settings=_make_settings(
            streaming_llm_enabled=True,
            streaming_tts_enabled=True,
            tts_provider="mock",
            tts_first_clause_min_chars=8,
            tts_subsequent_clause_min_chars=8,
        ),
    )
    sess_fb = StreamingSessionManager(
        session_store=_FakeStubStore("s-fb"),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=TTSProviderRouter(
            providers={"mock": _FallbackTTSProvider(fb_flag)},
            default_provider="mock",
            default_codec_name="pcm_s16le_24k",
            default_voice_id="EXAVITQu4vr4xnSDxMaL",
        ),
        response_coordinator=coord_fb,
    ).create_session(session_id="s-fb", websocket=_FakeWS())
    sess_fb.start_background_tasks()
    try:
        await sess_fb.handle_text_message(
            build_json_envelope(
                event_type="session.start",
                session_id="s-fb",
                turn_id=None,
                response_id=None,
                generation_id=0,
                seq=1,
                ts_ms=1,
                payload={"response_mode": "llm_stream"},
            )
        )
        tok_fb = TurnCancellationToken(generation_id=sess_fb.generation_fence.advance())
        ho_fb = STTTranscriptHandoff(
            session_id="s-fb",
            turn_id="t-fb",
            generation_id=tok_fb.generation_id,
            provider="mock",
            mode="batch",
            text="Track ORD-101",
            is_valid=True,
            language="en",
            duration_seconds=1.0,
            stt_ms=1.0,
            raw_text="Track ORD-101",
        )
        task_fb = asyncio.create_task(
            coord_fb.handle_transcript_handoff(session=sess_fb, handoff=ho_fb, response_id="r-fb", token=tok_fb)
        )
        await asyncio.wait_for(tts_cancel_started.wait(), timeout=2.0)
        task_fb.cancel()
        await asyncio.sleep(0)
        assert not task_fb.done()
        task_fb.cancel()
        await asyncio.sleep(0)
        assert not task_fb.done()
        tts_cancel_release.set()
        with pytest.raises(asyncio.CancelledError):
            await task_fb
        assert tts_cancel_done["ok"] is True
    finally:
        await sess_fb.cleanup(reason="fb_done")
