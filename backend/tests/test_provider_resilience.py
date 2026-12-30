"""Unit and lifecycle tests for TimeoutBudget, RetryPolicy, and lease-based ProviderCircuitBreaker."""

import asyncio
import pytest

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.providers.errors import (
    NormalizedProviderError,
    ProviderCircuitOpenError,
)
from app.services.streaming.providers.resilience import (
    ProviderCircuitBreaker,
    ProviderCircuitRegistry,
    RetryPolicy,
    TimeoutBudget,
    execute_with_retry,
)


def _transient_err(
    *,
    layer: str = "llm",
    provider: str = "openai_compatible",
    category: str = "transient_upstream",
    code: str = "llm_provider_error",
    retryable: bool = True,
    retry_after_seconds: float | None = None,
) -> NormalizedProviderError:
    return NormalizedProviderError(
        layer=layer,  # type: ignore[arg-type]
        provider=provider,
        category=category,  # type: ignore[arg-type]
        code=code,
        message="synthetic failure",
        retryable=retryable,
        retry_after_seconds=retry_after_seconds,
    )


def test_timeout_budget_monotonic_bounds_and_bool_rejection() -> None:
    now = [100.0]
    budget = TimeoutBudget(
        connect_seconds=1.0,
        first_event_seconds=2.0,
        overall_seconds=3.0,
        clock=lambda: now[0],
    )
    assert budget.remaining_overall() == pytest.approx(3.0)
    assert budget.remaining_connect() == pytest.approx(1.0)
    assert budget.remaining_first_event() == pytest.approx(2.0)

    now[0] = 102.5
    assert budget.elapsed_seconds() == pytest.approx(2.5)
    assert budget.remaining_overall() == pytest.approx(0.5)
    assert budget.remaining_connect() == pytest.approx(0.5)
    assert budget.remaining_first_event() == pytest.approx(0.5)

    # Backwards clock jump is clamped safely to 0 elapsed.
    now[0] = 90.0
    assert budget.elapsed_seconds() == 0.0

    # Exhausted budget clamps remaining to 0.0.
    now[0] = 110.0
    assert budget.remaining_overall() == 0.0

    for bad_kwargs in (
        {"connect_seconds": True, "first_event_seconds": 1.0, "overall_seconds": 2.0},
        {"connect_seconds": 1.0, "first_event_seconds": False, "overall_seconds": 2.0},
        {"connect_seconds": 1.0, "first_event_seconds": 1.0, "overall_seconds": True},
        {"connect_seconds": float("nan"), "first_event_seconds": 1.0, "overall_seconds": 2.0},
        {"connect_seconds": 3.0, "first_event_seconds": 1.0, "overall_seconds": 2.0},
        {"connect_seconds": 1.0, "first_event_seconds": 3.0, "overall_seconds": 2.0},
        {"connect_seconds": 0.0, "first_event_seconds": 1.0, "overall_seconds": 2.0},
    ):
        with pytest.raises(ValueError):
            TimeoutBudget(**bad_kwargs)  # type: ignore[arg-type]


def test_retry_policy_bounds_and_delay_clamping() -> None:
    policy = RetryPolicy(
        max_attempts=3,
        base_delay_seconds=0.1,
        max_delay_seconds=0.5,
        jitter_ratio=0.2,
    )
    assert policy.compute_delay(1, rng_fn=lambda: 0.0) == pytest.approx(0.1)
    assert policy.compute_delay(1, rng_fn=lambda: 1.0) == pytest.approx(0.12)
    assert policy.compute_delay(2, rng_fn=lambda: 0.0) == pytest.approx(0.2)
    assert policy.compute_delay(3, rng_fn=lambda: 1.0) == pytest.approx(0.48)
    capped_policy = RetryPolicy(
        max_attempts=3,
        base_delay_seconds=0.2,
        max_delay_seconds=0.5,
        jitter_ratio=0.2,
    )
    assert capped_policy.compute_delay(3, rng_fn=lambda: 1.0) == pytest.approx(0.5)
    # Retry-After is respected but clamped to max_delay_seconds.
    assert policy.compute_delay(1, retry_after_seconds=0.25, rng_fn=lambda: 1.0) == pytest.approx(0.25)
    assert policy.compute_delay(1, retry_after_seconds=30.0, rng_fn=lambda: 0.0) == pytest.approx(0.5)

    for bad_kwargs in (
        {"max_attempts": 0},
        {"max_attempts": 4},
        {"max_attempts": True},
        {"base_delay_seconds": -0.1},
        {"base_delay_seconds": 2.0, "max_delay_seconds": 1.0},
        {"jitter_ratio": 1.5},
        {"jitter_ratio": False},
    ):
        with pytest.raises(ValueError):
            RetryPolicy(**bad_kwargs)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_execute_with_retry_succeeds_after_pre_output_transient_failure() -> None:
    now = [0.0]
    sleeps: list[float] = []
    attempts: list[int] = []

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)
        now[0] += delay

    async def _op(attempt: int, _budget: TimeoutBudget) -> str:
        attempts.append(attempt)
        if attempt == 1:
            raise _transient_err(category="rate_limited", code="llm_rate_limited", retry_after_seconds=0.2)
        return "ok"

    result = await execute_with_retry(
        _op,
        policy=RetryPolicy(max_attempts=2, base_delay_seconds=0.1, max_delay_seconds=0.5, jitter_ratio=0.0),
        budget=TimeoutBudget(connect_seconds=1.0, first_event_seconds=1.0, overall_seconds=2.0, clock=lambda: now[0]),
        layer="llm",
        provider="openai_compatible",
        sleep_fn=_sleep,
    )
    assert result == "ok"
    assert attempts == [1, 2]
    assert sleeps == [pytest.approx(0.2)]


@pytest.mark.asyncio
async def test_execute_with_retry_blocks_non_retryable_partial_output_and_budget_exhaustion() -> None:
    # Non-retryable categories (auth, quota) never retry.
    for cat, code in (("auth", "llm_auth_error"), ("quota_exhausted", "llm_quota_exhausted")):
        calls = 0

        async def _op(_attempt: int, _budget: TimeoutBudget) -> str:
            nonlocal calls
            calls += 1
            raise _transient_err(category=cat, code=code, retryable=True)

        with pytest.raises(NormalizedProviderError) as exc_info:
            await execute_with_retry(
                _op,
                policy=RetryPolicy(max_attempts=3, base_delay_seconds=0.05, max_delay_seconds=0.2, jitter_ratio=0.0),
                budget=TimeoutBudget(connect_seconds=1.0, first_event_seconds=1.0, overall_seconds=2.0),
                layer="llm",
                provider="openai_compatible",
            )
        assert exc_info.value.category == cat
        assert exc_info.value.retryable is False
        assert calls == 1

    # Partial output emitted blocks retry even on transient error.
    emitted = False
    partial_calls = 0

    async def _partial_op(_attempt: int, _budget: TimeoutBudget) -> str:
        nonlocal emitted, partial_calls
        partial_calls += 1
        emitted = True
        raise _transient_err(category="transient_upstream", code="llm_provider_error")

    with pytest.raises(NormalizedProviderError):
        await execute_with_retry(
            _partial_op,
            policy=RetryPolicy(max_attempts=3, base_delay_seconds=0.05, max_delay_seconds=0.2, jitter_ratio=0.0),
            budget=TimeoutBudget(connect_seconds=1.0, first_event_seconds=1.0, overall_seconds=2.0),
            layer="llm",
            provider="openai_compatible",
            has_emitted_output=lambda: emitted,
        )
    assert partial_calls == 1

    # Insufficient remaining budget skips sleep/retry.
    now = [0.0]
    budget_calls = 0
    slept = False

    async def _sleep(delay: float) -> None:
        nonlocal slept
        slept = True
        now[0] += delay

    async def _budget_op(_attempt: int, _budget: TimeoutBudget) -> str:
        nonlocal budget_calls
        budget_calls += 1
        now[0] = 0.95
        raise _transient_err(category="transient_upstream", code="llm_provider_error")

    with pytest.raises(NormalizedProviderError):
        await execute_with_retry(
            _budget_op,
            policy=RetryPolicy(max_attempts=2, base_delay_seconds=0.2, max_delay_seconds=0.5, jitter_ratio=0.0),
            budget=TimeoutBudget(connect_seconds=0.5, first_event_seconds=0.5, overall_seconds=1.0, clock=lambda: now[0]),
            layer="llm",
            provider="openai_compatible",
            sleep_fn=_sleep,
        )
    assert budget_calls == 1
    assert slept is False


@pytest.mark.asyncio
async def test_execute_with_retry_cancels_cooperatively_during_backoff() -> None:
    token = TurnCancellationToken(generation_id=1)
    entered_sleep = asyncio.Event()

    async def _blocking_sleep(_delay: float) -> None:
        entered_sleep.set()
        await asyncio.sleep(30.0)

    attempts = 0

    async def _op(_attempt: int, _budget: TimeoutBudget) -> str:
        nonlocal attempts
        attempts += 1
        raise _transient_err(category="transient_upstream", code="llm_provider_error")

    task = asyncio.create_task(
        execute_with_retry(
            _op,
            policy=RetryPolicy(max_attempts=2, base_delay_seconds=5.0, max_delay_seconds=10.0, jitter_ratio=0.0),
            budget=TimeoutBudget(connect_seconds=10.0, first_event_seconds=10.0, overall_seconds=30.0),
            layer="llm",
            provider="openai_compatible",
            cancel_token=token,
            sleep_fn=_blocking_sleep,
        )
    )
    await asyncio.wait_for(entered_sleep.wait(), timeout=1.0)
    token.cancel("barge_in")
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)
    assert attempts == 1


def test_circuit_breaker_transitions_read_only_check_and_probe_lease_release() -> None:
    now = [10.0]
    breaker = ProviderCircuitBreaker(
        layer="tts",
        provider="sarvam",
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        clock=lambda: now[0],
    )

    # Non-retryable errors do NOT trip the breaker.
    p = breaker.acquire_permit()
    p.record_failure(_transient_err(layer="tts", provider="sarvam", category="auth", code="tts_auth_error"))
    p = breaker.acquire_permit()
    p.record_failure(
        _transient_err(layer="tts", provider="sarvam", category="quota_exhausted", code="tts_quota_exhausted")
    )
    assert breaker.peek_state() == "closed"

    # Two retryable failures open the circuit.
    p1 = breaker.acquire_permit()
    p1.record_failure(_transient_err(layer="tts", provider="sarvam", category="timeout", code="tts_stream_timeout"))
    assert breaker.peek_state() == "closed"
    p2 = breaker.acquire_permit()
    p2.record_failure(
        _transient_err(layer="tts", provider="sarvam", category="transient_upstream", code="tts_upstream_error")
    )
    assert breaker.peek_state() == "open"
    with pytest.raises(ProviderCircuitOpenError) as exc_info:
        breaker.check_not_open()
    assert exc_info.value.code == "tts_circuit_open"

    # After recovery timeout, read-only check_not_open()/peek_state() do NOT mutate state or acquire probe slot.
    now[0] = 20.0
    assert breaker.peek_state() == "half_open"
    breaker.check_not_open()
    assert breaker._state == "open"  # Still not mutated by read-only checks.

    # First acquire_permit() transitions open -> half_open and holds the single probe slot.
    probe1 = breaker.acquire_permit()
    assert probe1.is_probe is True
    with pytest.raises(ProviderCircuitOpenError):
        breaker.acquire_permit()

    # Cancel / release frees the half-open probe slot without reopening or leaking it.
    probe1.release()
    probe1.release()  # Idempotent.
    probe2 = breaker.acquire_permit()
    assert probe2.is_probe is True

    # Failed probe re-opens circuit with fresh cooldown.
    probe2.record_failure(_transient_err(layer="tts", provider="sarvam", category="timeout", code="tts_stream_timeout"))
    assert breaker.peek_state() == "open"

    # After second cooldown, successful probe closes circuit.
    now[0] = 31.0
    probe3 = breaker.acquire_permit()
    assert probe3.is_probe is True
    probe3.record_success()
    probe3.release()  # No-op after settlement.
    assert breaker.peek_state() == "closed"


def test_circuit_registry_disabled_by_default_and_supports_read_only_vs_permit() -> None:
    disabled = ProviderCircuitRegistry(enabled=False)
    disabled.check_not_open("stt", "sarvam")
    permit = disabled.acquire_permit("stt", "sarvam")
    assert permit.is_probe is False
    permit.record_failure(_transient_err(layer="stt", provider="sarvam"))
    assert disabled.peek_state("stt", "sarvam") is None

    now = [0.0]
    enabled = ProviderCircuitRegistry(
        enabled=True,
        failure_threshold=1,
        recovery_timeout_seconds=5.0,
        clock=lambda: now[0],
    )
    p = enabled.acquire_permit("stt", "sarvam")
    p.record_failure(_transient_err(layer="stt", provider="sarvam"))
    assert enabled.peek_state("stt", "sarvam") == "open"
    with pytest.raises(ProviderCircuitOpenError) as exc_info:
        enabled.check_not_open("stt", "sarvam")
    assert exc_info.value.code == "stt_circuit_open"


@pytest.mark.asyncio
async def test_streaming_session_stt_circuit_permit_lifecycle() -> None:
    import json
    from typing import Any
    from app.services.streaming.lifecycle import ActiveStreamRegistry
    from app.services.streaming.session_manager import StreamingSession
    from app.services.streaming.stt.base import StreamingSTTProvider, StreamingSTTSession, STTSessionConfig
    from app.services.streaming.stt.events import (
        AudioFormatSpec,
        STTCapabilities,
        STTErrorEvent,
        STTFinalTranscriptEvent,
    )
    from app.services.streaming.stt.router import STTRouteDecision

    class _FakeSTTWS:
        def __init__(self) -> None:
            self.sent_text: list[str] = []

        async def receive(self) -> dict[str, Any]:
            return {"type": "websocket.disconnect"}

        async def send_text(self, data: str) -> None:
            self.sent_text.append(data)

        async def send_bytes(self, _data: bytes) -> None:
            pass

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            pass

    class _ScriptedSTTSession(StreamingSTTSession):
        def __init__(
            self,
            mode: str,
            caps: STTCapabilities,
            cancel_token: TurnCancellationToken | None,
        ) -> None:
            self._mode = mode
            self._caps = caps
            self._cancel_token = cancel_token
            self._closed = False
            self._started = asyncio.Event()
            self.cancel_wait = asyncio.Event()

        @property
        def capabilities(self) -> STTCapabilities:
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            self._started.set()

        async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
            del pcm_bytes, is_eos

        async def finish_input(self) -> None:
            return None

        async def cancel(self, reason: str = "cancelled") -> None:
            del reason
            self._closed = True

        async def events(self):
            if self._mode == "error":
                yield STTErrorEvent(
                    code="stt_network_error",
                    message="reset",
                    provider="mock_stt",
                    retryable=True,
                )
            elif self._mode == "block":
                self.cancel_wait.set()
                await asyncio.sleep(30.0)
            elif self._mode == "final":
                yield STTFinalTranscriptEvent(
                    text="track my order",
                    provider="mock_stt",
                    is_valid=True,
                    stt_ms=5.0,
                    language="en-IN",
                )

        async def close(self) -> None:
            self._closed = True

    class _ScriptedSTTProvider(StreamingSTTProvider):
        def __init__(self) -> None:
            self.modes: list[str] = []
            self.create_calls = 0
            self.last_session: _ScriptedSTTSession | None = None
            self.caps = STTCapabilities(
                provider_name="mock_stt",
                model_name="mock-v1",
                tier="streaming",
                supports_streaming_input=True,
                supports_partial_transcripts=True,
                supports_final_transcript=True,
                supports_cancellation=True,
                supports_language_detection=True,
                supported_audio_formats=(AudioFormatSpec(encoding="pcm_s16le", sample_rate=16000),),
                supported_languages=("en-IN",),
                requires_endpoint_signal=True,
            )

        @property
        def capabilities(self) -> STTCapabilities:
            return self.caps

        def is_configured(self) -> bool:
            return True

        def create_session(self, config: STTSessionConfig, *, cancel_token: TurnCancellationToken | None = None) -> StreamingSTTSession:
            del config
            self.create_calls += 1
            mode = self.modes.pop(0)
            sess = _ScriptedSTTSession(mode, self.caps, cancel_token)
            self.last_session = sess
            return sess

    class _Store:
        async def get_session(self, _sid: str) -> Any:
            return None

    now = [0.0]
    circ = ProviderCircuitRegistry(
        enabled=True,
        failure_threshold=1,
        recovery_timeout_seconds=10.0,
        clock=lambda: now[0],
    )
    provider = _ScriptedSTTProvider()
    route = STTRouteDecision(
        provider_name="mock_stt",
        provider=provider,
        requested_provider="mock_stt",
        requested_mode="streaming",
        effective_mode="streaming",
        capabilities=provider.caps,
        fallback_used=False,
    )
    ws = _FakeSTTWS()
    session = StreamingSession(
        session_id="sess-stt-circ",
        websocket=ws,
        session_store=_Store(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        circuit_registry=circ,
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        # 1. Retryable STTErrorEvent trips breaker open.
        provider.modes.append("error")
        s1 = await session._ensure_stt_session_started(route, 16000, turn_id="t-1")
        assert s1 is not None
        for _ in range(50):
            if circ.peek_state("stt", "mock_stt") == "open":
                break
            await asyncio.sleep(0.01)
        assert circ.peek_state("stt", "mock_stt") == "open"

        # 2. Next turn sees open circuit -> emits stt_circuit_open without creating session.
        calls_before = provider.create_calls
        s_blocked = await session._ensure_stt_session_started(route, 16000, turn_id="t-2")
        assert s_blocked is None
        assert provider.create_calls == calls_before
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        assert any(
            json.loads(m)["payload"].get("code") == "stt_circuit_open"
            for m in ws.sent_text
            if '"session.error"' in m
        )

        # 3. Advance past recovery -> cancelled half-open probe releases slot without reopening.
        now[0] = 11.0
        provider.modes.append("block")
        s_probe_cancel = await session._ensure_stt_session_started(route, 16000, turn_id="t-3")
        assert s_probe_cancel is not None
        assert provider.last_session is not None
        await asyncio.wait_for(provider.last_session.cancel_wait.wait(), timeout=1.0)
        session._cancel_active_stt_turn("user_cancel")
        await session._run_pending_stt_cleanups()
        assert circ.peek_state("stt", "mock_stt") == "half_open"

        # 4. Subsequent half-open probe with valid final transcript closes breaker.
        provider.modes.append("final")
        s_probe_ok = await session._ensure_stt_session_started(route, 16000, turn_id="t-4")
        assert s_probe_ok is not None
        for _ in range(50):
            if circ.peek_state("stt", "mock_stt") == "closed":
                break
            await asyncio.sleep(0.01)
        assert circ.peek_state("stt", "mock_stt") == "closed"

        # 5. L7/R2-L6: STT start_task failure in half_open releases probe slot & re-opens breaker.
        trip_p = circ.acquire_permit("stt", "mock_stt")
        trip_p.record_failure(_transient_err(layer="stt", provider="mock_stt"))
        assert circ.peek_state("stt", "mock_stt") == "open"
        now[0] = 22.0
        assert circ.peek_state("stt", "mock_stt") == "half_open"

        class _FailStartSession(_ScriptedSTTSession):
            async def start(self) -> None:
                raise ConnectionError("connect boom")

        orig_create = provider.create_session

        def _create_fail_start(config: STTSessionConfig, *, cancel_token: TurnCancellationToken | None = None):
            del config
            return _FailStartSession("error", provider.caps, cancel_token)

        provider.create_session = _create_fail_start  # type: ignore[method-assign]
        s_fail_start = await session._ensure_stt_session_started(route, 16000, turn_id="t-fail-start")
        assert s_fail_start is None
        assert circ.peek_state("stt", "mock_stt") == "open"
        provider.create_session = orig_create  # type: ignore[method-assign]

        # 6. L4: Invalid final transcript followed by _on_final_transcript TimeoutError does NOT trip STT circuit.
        now[0] = 35.0

        class _InvalidFinalSession(_ScriptedSTTSession):
            async def events(self):
                yield STTFinalTranscriptEvent(
                    text="",
                    provider="mock_stt",
                    is_valid=False,
                    stt_ms=4.0,
                    language="en-IN",
                    failure_reason="empty_transcript",
                )

        def _create_invalid_final(config: STTSessionConfig, *, cancel_token: TurnCancellationToken | None = None):
            del config
            return _InvalidFinalSession("final", provider.caps, cancel_token)

        async def _timeout_cb(_handoff) -> None:
            raise TimeoutError("downstream callback timeout")

        session._on_final_transcript = _timeout_cb
        provider.create_session = _create_invalid_final  # type: ignore[method-assign]
        s_inv = await session._ensure_stt_session_started(route, 16000, turn_id="t-inv")
        assert s_inv is not None
        for _ in range(50):
            if len(session._inflight_stt_tokens) == 0:
                break
            await asyncio.sleep(0.01)
        assert circ.peek_state("stt", "mock_stt") == "half_open"
        probe = circ.acquire_permit("stt", "mock_stt")
        assert probe.is_probe is True
        probe.release()
    finally:
        await session.cleanup()


def test_circuit_breaker_ignores_stale_non_probe_settlements_in_half_open() -> None:
    """M28-IMPL-L5/R2-L1: stale non-probe permits cannot corrupt open or half_open states."""
    now = [0.0]
    breaker = ProviderCircuitBreaker(
        layer="llm",
        provider="openai_compatible",
        failure_threshold=1,
        recovery_timeout_seconds=10.0,
        clock=lambda: now[0],
    )
    stale_ok_open = breaker.acquire_permit()
    stale_fail_open = breaker.acquire_permit()
    stale_ok = breaker.acquire_permit()
    stale_fail = breaker.acquire_permit()
    trip = breaker.acquire_permit()
    trip.record_failure(_transient_err(layer="llm", provider="openai_compatible"))
    assert breaker.peek_state() == "open"

    # M28-IMPL-R2-L1: stale non-probe settlements while OPEN must be ignored.
    stale_ok_open.record_success()
    assert breaker._state == "open"
    prev_opened_at = breaker._opened_at
    prev_failures = breaker._consecutive_failures
    stale_fail_open.record_failure(_transient_err(layer="llm", provider="openai_compatible"))
    assert breaker._state == "open"
    assert breaker._opened_at == prev_opened_at
    assert breaker._consecutive_failures == prev_failures

    now[0] = 11.0
    probe = breaker.acquire_permit()
    assert probe.is_probe is True

    # Stale non-probe success/failure must be ignored while probe is in flight.
    stale_ok.record_success()
    assert breaker._state == "half_open"
    assert breaker._half_open_probe_in_flight is True
    stale_fail.record_failure(_transient_err(layer="llm", provider="openai_compatible"))
    assert breaker._state == "half_open"
    assert breaker._half_open_probe_in_flight is True

    probe.record_success()
    assert breaker.peek_state() == "closed"
    assert breaker._half_open_probe_in_flight is False


@pytest.mark.asyncio
async def test_coordinator_cancelled_tts_token_trailing_error_does_not_trip_circuit() -> None:
    """M28-IMPL-M5: Case A tts_token cancel with parent active ignores trailing TTSErrorEvent."""
    from app.services.streaming.lifecycle import ActiveStreamRegistry
    from app.services.streaming.llm.coordinator import StreamingResponseCoordinator, _TTSTurnState
    from app.services.streaming.session_manager import StreamingSession
    from app.services.streaming.tts.base import StreamingTTSProvider, StreamingTTSSession
    from app.services.streaming.tts.events import TTSErrorEvent
    from app.services.streaming.tts.providers.mock import MockStreamingTTSProvider
    from app.services.streaming.tts.router import TTSProviderRouter
    from app.core.config import Settings

    class _NoopWS:
        async def receive(self):
            return {"type": "websocket.disconnect"}

        async def send_text(self, _d: str) -> None:
            pass

        async def send_bytes(self, _d: bytes) -> None:
            pass

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            pass

    class _Store:
        async def get_session(self, _sid: str):
            return None

    base_caps = MockStreamingTTSProvider().capabilities
    parent = TurnCancellationToken(generation_id=1)
    tts_tok = parent.create_child()

    class _CancelThenErrorSession(StreamingTTSSession):
        @property
        def capabilities(self):
            return base_caps

        @property
        def is_closed(self) -> bool:
            return False

        async def start(self) -> None:
            pass

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            del text, flush

        async def finish_input(self) -> None:
            pass

        async def events(self):
            tts_tok.cancel("case_a_poison")
            yield TTSErrorEvent(code="tts_upstream_error", message="late err", retryable=True)

        async def cancel(self, reason: str = "cancelled") -> None:
            del reason

        async def close(self) -> None:
            pass

    class _Prov(StreamingTTSProvider):
        @property
        def capabilities(self):
            return base_caps

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(self, config, *, cancel_token=None):
            del config, cancel_token
            return _CancelThenErrorSession()

        async def close(self) -> None:
            pass

    circ = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    router = TTSProviderRouter(
        providers={"mock": _Prov()},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="mock_voice",
        default_voice_ids_by_provider={"mock": "mock_voice"},
    )
    coord = StreamingResponseCoordinator(
        orchestrator=None,  # type: ignore[arg-type]
        circuit_registry=circ,
        settings=Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=True),
    )
    session = StreamingSession(
        session_id="sess-m5-tts",
        websocket=_NoopWS(),
        session_store=_Store(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        state = _TTSTurnState(tts_token=tts_tok)
        stopped = asyncio.Event()
        cq: asyncio.Queue[str | None] = asyncio.Queue()
        cq.put_nowait("Hello world")
        cq.put_nowait(None)
        await coord._run_tts_consumer(
            session=session,
            route=router.resolve(requested_provider="mock"),
            clause_queue=cq,
            tts_stopped_event=stopped,
            parent_token=parent,
            state=state,
            turn_id="t1",
            response_id="r1",
            source_mode="deterministic",
            started_at=0.0,
        )
        assert parent.is_cancelled is False
        assert circ.peek_state("tts", "mock") == "closed"
    finally:
        await session.cleanup()
