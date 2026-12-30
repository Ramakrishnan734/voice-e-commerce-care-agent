"""Offline tests for OpenAICompatibleResponseStreamer, SSRF validation, LLMProviderRouter, and session routing."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.services.session_store import RedisSessionStore
from app.services.streaming.lifecycle import ActiveStreamRegistry, TurnCancellationToken
from app.services.streaming.llm.events import StreamingLLMError
from app.services.streaming.llm.grounding import GroundedStreamRequest, GroundingContext
from app.services.streaming.llm.mock_streamer import MockResponseStreamer
from app.services.streaming.llm.openai_compatible_streamer import (
    ALLOWED_OPENAI_COMPAT_ALIASES,
    MAX_SSE_LINE_BYTES,
    MAX_SSE_TOTAL_BYTES,
    OpenAICompatibleResponseStreamer,
)
from app.services.streaming.llm.router import (
    LLMConfigurationError,
    LLMProviderRouter,
    create_llm_provider_router,
)
from app.services.streaming.providers.errors import (
    NormalizedProviderError,
    ProviderCircuitOpenError,
    validate_openai_compat_base_url,
)
from app.services.streaming.providers.resilience import ProviderCircuitRegistry, RetryPolicy
from app.services.streaming.session_manager import StreamingSession


def _make_request() -> GroundedStreamRequest:
    return GroundedStreamRequest(
        system_prompt="You are VoiceCare.",
        user_prompt="Where is my order?",
        context=GroundingContext(
            intent="order_status",
            action_performed=None,
            status="success",
            authoritative_summary="Your order is in transit.",
            verified_facts={"order_id": "ORD-123"},
            sanitized_transcript="Where is my order?",
            is_authenticated=True,
            language="en",
        ),
    )


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        pass


class _DummySessionStore:
    def __init__(self) -> None:
        self.state = type(
            "_State",
            (),
            {
                "status": "active",
                "state_version": 1,
                "turn_count": 0,
                "conversation_history": [],
            },
        )()

    async def get_session(self, _session_id: str) -> Any:
        return self.state


def _sse_bytes(chunks: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://api.openai.com/v1",  # http rejected in prod
        "https://localhost/v1",
        "https://localhost./v1",
        "https://svc.local/v1",
        "https://svc.internal/v1",
        "https://127.0.0.1/v1",
        "https://127.1/v1",
        "https://0x7f000001/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://100.64.0.1/v1",  # CGNAT
        "https://100.100.100.200/v1",  # cloud metadata CGNAT
        "https://224.0.0.1/v1",  # IPv4 multicast
        "https://[ff02::1]/v1",  # IPv6 multicast
        "https://[::ffff:169.254.169.254]/v1",  # IPv4-mapped metadata
        "https://[fe80::1%25eth0]/v1",  # zone id
        "https://user:pass@api.openai.com/v1",  # userinfo
        "https://api.openai.com/v1?key=secret",  # query
        "https://api.openai.com/v1#frag",  # fragment
        "ftp://api.openai.com/v1",
        "https://api.openai.com/v1\r\nX-Inject: 1",
    ],
)
def test_ssrf_url_validation_rejects_unsafe_prod_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_openai_compat_base_url(bad_url, is_production=True)


def test_ssrf_url_validation_allows_https_prod_and_localhost_dev() -> None:
    assert (
        validate_openai_compat_base_url("https://api.openai.com/v1/", is_production=True)
        == "https://api.openai.com/v1"
    )
    assert (
        validate_openai_compat_base_url("http://localhost:8000/v1", is_production=False)
        == "http://localhost:8000/v1"
    )
    assert (
        validate_openai_compat_base_url("http://127.0.0.1:11434/v1", is_production=False)
        == "http://127.0.0.1:11434/v1"
    )
    assert (
        validate_openai_compat_base_url("http://[::1]:8000/v1", is_production=False)
        == "http://[::1]:8000/v1"
    )
    with pytest.raises(ValueError):
        validate_openai_compat_base_url("http://169.254.169.254/v1", is_production=False)


def test_alias_allowlist_and_model_validation() -> None:
    assert ALLOWED_OPENAI_COMPAT_ALIASES == frozenset({"openai_compatible", "openai", "gemini"})
    for alias in ALLOWED_OPENAI_COMPAT_ALIASES:
        s = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", provider_name=alias)
        assert s.provider_name == alias
    with pytest.raises(ValueError, match="Unsupported OpenAI-compatible"):
        OpenAICompatibleResponseStreamer(api_key="sk-test-1234", provider_name="groq")
    with pytest.raises(ValueError, match="model must be"):
        OpenAICompatibleResponseStreamer(api_key="sk-test-1234", model="bad\nmodel")


@pytest.mark.asyncio
async def test_sse_streaming_sends_zero_tool_keys_and_streams_tokens() -> None:
    seen_payloads: list[dict[str, Any]] = []
    seen_follow_redirects: list[Any] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        body = _sse_bytes(
            [
                {"choices": [{"delta": {"content": "Your order "}}]},
                {"choices": [{"delta": {"content": "is shipped."}, "finish_reason": "stop"}]},
            ]
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "TEXT/EVENT-STREAM; charset=utf-8"},
            content=body,
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    orig_stream = client.stream

    def _spy_stream(*args: Any, **kwargs: Any) -> Any:
        seen_follow_redirects.append(kwargs.get("follow_redirects"))
        return orig_stream(*args, **kwargs)

    client.stream = _spy_stream  # type: ignore[method-assign]
    streamer = OpenAICompatibleResponseStreamer(
        api_key="sk-live-secret-placeholder",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        provider_name="openai",
        http_client=client,
    )
    try:
        token = TurnCancellationToken(generation_id=1)
        deltas = [d async for d in streamer.stream_response(_make_request(), cancel_token=token)]
        assert "".join(d.text for d in deltas) == "Your order is shipped."
        assert seen_follow_redirects == [False]
        assert len(seen_payloads) == 1
        sent = seen_payloads[0]
        assert sent["stream"] is True
        assert "tools" not in sent
        assert "tool_choice" not in sent
        assert "functions" not in sent
        assert "function_call" not in sent
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "headers", "expected_code", "expected_retryable", "expected_retry_after"),
    [
        (302, {"Location": "https://evil.example/steal"}, "llm_protocol_error", False, None),
        (401, {}, "llm_auth_error", False, None),
        (402, {}, "llm_quota_exhausted", False, None),
        (408, {}, "llm_connect_timeout", True, None),
        (429, {"Retry-After": "120"}, "llm_rate_limited", True, 60.0),
        (503, {}, "llm_provider_error", True, None),
    ],
)
async def test_http_error_statuses_and_redirect_rejection(
    status: int,
    headers: dict[str, str],
    expected_code: str,
    expected_retryable: bool,
    expected_retry_after: float | None,
) -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, text="sensitive sk-secret-value")

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    streamer = OpenAICompatibleResponseStreamer(
        api_key="sk-secret-value",
        http_client=client,
    )
    try:
        token = TurnCancellationToken(generation_id=1)
        with pytest.raises(StreamingLLMError) as exc_info:
            async for _ in streamer.stream_response(_make_request(), cancel_token=token):
                pass
        assert exc_info.value.code == expected_code
        assert exc_info.value.retryable is expected_retryable
        assert exc_info.value.retry_after_seconds == expected_retry_after
        assert "sk-secret-value" not in exc_info.value.message
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_sse_content_type_and_line_and_total_byte_caps() -> None:
    # Bad Content-Type fails with protocol error.
    client_ct = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, headers={"Content-Type": "application/json"}, content=b"{}")
        )
    )
    s_ct = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=client_ct)
    try:
        with pytest.raises(StreamingLLMError) as exc_ct:
            async for _ in s_ct.stream_response(_make_request(), cancel_token=TurnCancellationToken(1)):
                pass
        assert exc_ct.value.code == "llm_protocol_error"
    finally:
        await client_ct.aclose()

    # Oversized single SSE line (> 64 KiB) fails cleanly.
    oversized_line = b"data: " + (b"a" * (MAX_SSE_LINE_BYTES + 16)) + b"\n\n"
    client_line = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=oversized_line,
            )
        )
    )
    s_line = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=client_line)
    try:
        with pytest.raises(StreamingLLMError) as exc_line:
            async for _ in s_line.stream_response(_make_request(), cancel_token=TurnCancellationToken(1)):
                pass
        assert exc_line.value.code == "llm_protocol_error"
    finally:
        await client_line.aclose()

    # Oversized total SSE body (> 1 MiB) fails cleanly.
    line_chunk = b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
    repeats = (MAX_SSE_TOTAL_BYTES // len(line_chunk)) + 10
    client_total = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=line_chunk * repeats,
            )
        )
    )
    s_total = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=client_total)
    try:
        with pytest.raises(StreamingLLMError) as exc_total:
            async for _ in s_total.stream_response(_make_request(), cancel_token=TurnCancellationToken(1)):
                pass
        assert exc_total.value.code == "llm_protocol_error"
    finally:
        await client_total.aclose()


@pytest.mark.asyncio
async def test_pre_output_retry_policy_recovers_from_503_before_first_token() -> None:
    calls = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="temporary")
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_bytes([{"choices": [{"delta": {"content": "Recovered"}, "finish_reason": "stop"}]}]),
        )

    async def _noop_sleep(_delay: float) -> None:
        return None

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    streamer = OpenAICompatibleResponseStreamer(
        api_key="sk-test-1234",
        http_client=client,
        retry_policy=RetryPolicy(max_attempts=2, base_delay_seconds=0.05, max_delay_seconds=0.2, jitter_ratio=0.0),
        sleep_fn=_noop_sleep,
    )
    try:
        deltas = [d async for d in streamer.stream_response(_make_request(), cancel_token=TurnCancellationToken(1))]
        assert calls == 2
        assert "".join(d.text for d in deltas) == "Recovered"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_llm_router_and_session_manager_llm_provider_switching_and_circuit_guard() -> None:
    # Factory forbids mock in production.
    prod = Settings(app_env="production", streaming_llm_enabled=True)
    with pytest.raises(ValueError, match="Mock LLM"):
        create_llm_provider_router(prod, mock_provider=MockResponseStreamer())

    circ = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    mock_llm = MockResponseStreamer(model_name="mock-a")
    compat_llm = OpenAICompatibleResponseStreamer(
        api_key="sk-compat-key",
        provider_name="openai_compatible",
        model="gpt-4o-mini",
    )
    router = LLMProviderRouter(
        providers={"mock": mock_llm, "openai_compatible": compat_llm},
        default_provider="mock",
        circuit_registry=circ,
    )
    assert router.resolve().provider_name == "mock"
    with pytest.raises(LLMConfigurationError) as exc_unknown:
        router.resolve(requested_provider="nonexistent")
    assert exc_unknown.value.code == "invalid_llm_provider"

    # Trip openai_compatible circuit.
    permit = circ.acquire_permit("llm", "openai_compatible")
    permit.record_failure(
        NormalizedProviderError(
            layer="llm",
            provider="openai_compatible",
            category="transient_upstream",
            code="llm_provider_error",
            message="down",
            retryable=True,
        )
    )
    with pytest.raises(ProviderCircuitOpenError):
        router.resolve(requested_provider="openai_compatible")

    # Without response_coordinator, session.ready honestly advertises llm_provider="none".
    ws_no_coord = _FakeWebSocket()
    session_no_coord = StreamingSession(
        session_id="sess-llm-m28-no-coord",
        websocket=ws_no_coord,
        session_store=_DummySessionStore(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        llm_router=router,
        circuit_registry=circ,
        response_coordinator=None,
        start_uplink_consumer=False,
    )
    session_no_coord.start_background_tasks()
    try:
        await session_no_coord._handle_session_start({"llm_provider": "mock"})
        await asyncio.wait_for(session_no_coord._downlink_idle.wait(), timeout=1.0)
        ready_no_coord = [json.loads(t) for t in ws_no_coord.sent_text if '"session.ready"' in t]
        assert ready_no_coord and ready_no_coord[0]["payload"]["llm_provider"] == "none"
        assert ready_no_coord[0]["payload"]["llm_streaming"] is False
    finally:
        await session_no_coord.cleanup()

    # With a coordinator attached, session.start sets llm_provider & session.config rejects tripped circuit atomically.
    class _StubCoord:
        _llm_router = router
        _settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=False)
        is_llm_streaming_ready = True
        default_llm_provider_name = "mock"
        model_name = "mock-a"

    ws = _FakeWebSocket()
    session = StreamingSession(
        session_id="sess-llm-m28",
        websocket=ws,
        session_store=_DummySessionStore(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        llm_router=router,
        circuit_registry=circ,
        response_coordinator=_StubCoord(),
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        await session._handle_session_start({"llm_provider": "mock"})
        assert session.active_llm_route is not None
        assert session.active_llm_route.provider_name == "mock"
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        ready_payloads = [json.loads(t) for t in ws.sent_text if '"session.ready"' in t]
        assert ready_payloads and ready_payloads[0]["payload"]["llm_provider"] == "mock"

        # Switching to open-circuit provider emits llm_circuit_open and preserves mock route.
        await session._handle_session_config({"llm_provider": "openai_compatible"})
        assert session.active_llm_route.provider_name == "mock"
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        err_payloads = [json.loads(t) for t in ws.sent_text if '"session.error"' in t]
        assert any(p["payload"].get("code") == "llm_circuit_open" for p in err_payloads)
    finally:
        await session.cleanup()


@pytest.mark.asyncio
async def test_coordinator_emits_provider_and_falls_back_on_open_llm_circuit() -> None:
    from contextlib import asynccontextmanager
    from app.contracts.agent_contracts import AgentOutput, ExtractedEntities
    from app.contracts.session_contracts import SessionState
    from app.orchestrator.graph import OrchestratorGraph
    from app.orchestrator.intent_classifier import IntentClassification
    from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
    from app.services.streaming.stt.events import STTTranscriptHandoff

    class _CASStore:
        def __init__(self, state: SessionState) -> None:
            self._data = {state.session_id: state.model_copy(deep=True)}
            self._lock = asyncio.Lock()

        @asynccontextmanager
        async def session_lock(self, _sid: str, **_kw: Any):
            async with self._lock:
                yield

        async def get_session(self, sid: str) -> SessionState | None:
            rec = self._data.get(sid)
            return rec.model_copy(deep=True) if rec is not None else None

        async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
            session.state_version = expected_version + 1
            self._data[session.session_id] = session.model_copy(deep=True)

    class _StubClassifier:
        async def classify(self, _transcript: str, _state: SessionState) -> IntentClassification:
            return IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            )

    class _StubOrderAgent:
        async def execute(self, _req: Any) -> AgentOutput:
            return AgentOutput(
                agent_name="order_agent",
                action_performed="track",
                status="success",
                customer_response="Order ORD-1001 is shipped.",
                structured_data={"order_id": "ORD-1001", "status": "shipped"},
            )

    sid = "sess-coord-llm-m28"
    store = _CASStore(SessionState(session_id=sid))
    settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=False)
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(),  # type: ignore[arg-type]
        settings=settings,
        agents={"order": _StubOrderAgent()},  # type: ignore[dict-item]
    )
    circ = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    mock_llm = MockResponseStreamer(tokens=["Order ", "ORD-1001 ", "shipped."], model_name="mock-m28")
    router = LLMProviderRouter(
        providers={"mock": mock_llm},
        default_provider="mock",
        circuit_registry=circ,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=graph,
        llm_router=router,
        circuit_registry=circ,
        settings=settings,
    )
    ws = _FakeWebSocket()
    session = StreamingSession(
        session_id=sid,
        websocket=ws,
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        llm_router=router,
        circuit_registry=circ,
        response_coordinator=coord,
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        # Turn 1: healthy mock LLM emits provider="mock" on start and end.
        tok1 = session.begin_response_generation(turn_id="turn-1", response_id="resp-1")
        handoff1 = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-1",
            generation_id=tok1.generation_id,
            provider="mock",
            mode="streaming",
            text="Where is ORD-1001?",
            is_valid=True,
            language="en",
            duration_seconds=0.5,
            stt_ms=5.0,
        )
        await coord.handle_transcript_handoff(
            session=session, handoff=handoff1, response_id="resp-1", token=tok1
        )
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        t1_msgs = [json.loads(t) for t in ws.sent_text]
        t1_start = next(m for m in t1_msgs if m["type"] == "llm.response_start")
        t1_end = next(m for m in t1_msgs if m["type"] == "llm.response_end")
        assert t1_start["payload"]["provider"] == "mock"
        assert t1_end["payload"]["provider"] == "mock"
        assert t1_end["payload"]["fallback_used"] is False

        # Trip LLM circuit -> Turn 2 falls back cleanly to deterministic with zero duplicate starts.
        ws.sent_text.clear()
        permit = circ.acquire_permit("llm", "mock")
        permit.record_failure(
            NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="transient_upstream",
                code="llm_provider_error",
                message="down",
                retryable=True,
            )
        )
        tok2 = session.begin_response_generation(turn_id="turn-2", response_id="resp-2")
        handoff2 = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-2",
            generation_id=tok2.generation_id,
            provider="mock",
            mode="streaming",
            text="Where is ORD-1001?",
            is_valid=True,
            language="en",
            duration_seconds=0.5,
            stt_ms=5.0,
        )
        await coord.handle_transcript_handoff(
            session=session, handoff=handoff2, response_id="resp-2", token=tok2
        )
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        t2_msgs = [json.loads(t) for t in ws.sent_text]
        t2_agent = [m for m in t2_msgs if m["type"] == "turn.agent_result"]
        t2_starts = [m for m in t2_msgs if m["type"] == "llm.response_start"]
        t2_ends = [m for m in t2_msgs if m["type"] == "llm.response_end"]
        assert len(t2_agent) == 1
        assert t2_agent[0]["payload"]["response_mode_effective"] == "deterministic"
        assert len(t2_starts) == 1
        assert t2_starts[0]["payload"]["mode"] == "deterministic"
        assert t2_starts[0]["payload"]["provider"] == "deterministic"
        assert len(t2_ends) == 1
        assert t2_ends[0]["payload"]["fallback_used"] is True
        assert t2_ends[0]["payload"]["fallback_reason"] == "circuit_open"
        assert not [t for t in session._tasks if "tts" in t.get_name().lower()]
    finally:
        await session.cleanup()


@pytest.mark.asyncio
async def test_timeout_exceptions_map_to_distinct_codes_and_retryability() -> None:
    # 1. ConnectTimeout -> llm_connect_timeout (retryable=True)
    def _connect_timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timed out")

    c1 = httpx.AsyncClient(transport=httpx.MockTransport(_connect_timeout))
    s1 = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=c1)
    try:
        with pytest.raises(StreamingLLMError) as exc1:
            async for _ in s1.stream_response(_make_request(), cancel_token=TurnCancellationToken(1)):
                pass
        assert exc1.value.code == "llm_connect_timeout"
        assert exc1.value.retryable is True
    finally:
        await c1.aclose()

    # 2. Pre-token ReadTimeout -> llm_first_token_timeout (retryable=True)
    class _PreTokenTimeoutStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ReadTimeout("read timed out before first token")
            yield b""  # pragma: no cover

    c2 = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_PreTokenTimeoutStream(),
            )
        )
    )
    s2 = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=c2)
    try:
        with pytest.raises(StreamingLLMError) as exc2:
            async for _ in s2.stream_response(_make_request(), cancel_token=TurnCancellationToken(2)):
                pass
        assert exc2.value.code == "llm_first_token_timeout"
        assert exc2.value.retryable is True
    finally:
        await c2.aclose()

    # 3. Mid-stream ReadTimeout after visible token -> llm_stream_timeout (retryable=False)
    class _MidStreamTimeoutStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
            raise httpx.ReadTimeout("read timed out mid-stream")

    c3 = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_MidStreamTimeoutStream(),
            )
        )
    )
    s3 = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=c3)
    try:
        received: list[str] = []
        with pytest.raises(StreamingLLMError) as exc3:
            async for delta in s3.stream_response(_make_request(), cancel_token=TurnCancellationToken(3)):
                received.append(delta.text)
        assert "".join(received) == "Hello "
        assert exc3.value.code == "llm_stream_timeout"
        assert exc3.value.retryable is False
    finally:
        await c3.aclose()


@pytest.mark.asyncio
async def test_cancel_closes_active_sse_stream() -> None:
    stream_closed = asyncio.Event()
    gate = asyncio.Event()

    class _BlockingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Start"}}]}\n\n'
            await gate.wait()
            yield b'data: {"choices":[{"delta":{"content":"Never"}}]}\n\n'

        async def aclose(self) -> None:
            stream_closed.set()

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_BlockingStream(),
            )
        )
    )
    streamer = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=client)
    try:
        token = TurnCancellationToken(generation_id=1)
        got: list[str] = []
        async for delta in streamer.stream_response(_make_request(), cancel_token=token):
            got.append(delta.text)
            token.cancel("barge_in")
        assert got == ["Start"]
        assert stream_closed.is_set()
    finally:
        gate.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_retry_policy_does_not_retry_on_401_402_post_token_or_cancel() -> None:
    async def _noop_sleep(_delay: float) -> None:
        return None

    retry_policy = RetryPolicy(
        max_attempts=2, base_delay_seconds=0.05, max_delay_seconds=0.2, jitter_ratio=0.0
    )

    for status, expected_code in ((401, "llm_auth_error"), (402, "llm_quota_exhausted")):
        calls = 0

        def _make_handler(code: int):
            def _handler(_request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(code, text="error")

            return _handler

        client = httpx.AsyncClient(transport=httpx.MockTransport(_make_handler(status)))
        streamer = OpenAICompatibleResponseStreamer(
            api_key="sk-test-1234",
            http_client=client,
            retry_policy=retry_policy,
            sleep_fn=_noop_sleep,
        )
        try:
            with pytest.raises(StreamingLLMError) as exc_info:
                async for _ in streamer.stream_response(_make_request(), cancel_token=TurnCancellationToken(1)):
                    pass
            assert exc_info.value.code == expected_code
            assert calls == 1
        finally:
            await client.aclose()

    # Post-first-token stream error must not retry.
    post_calls = 0

    class _PostTokenFailStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Partial"}}]}\n\n'
            raise httpx.ReadError("connection dropped")

    def _post_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        post_calls += 1
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=_PostTokenFailStream(),
        )

    client_post = httpx.AsyncClient(transport=httpx.MockTransport(_post_handler))
    s_post = OpenAICompatibleResponseStreamer(
        api_key="sk-test-1234",
        http_client=client_post,
        retry_policy=retry_policy,
        sleep_fn=_noop_sleep,
    )
    try:
        with pytest.raises(StreamingLLMError):
            async for _ in s_post.stream_response(_make_request(), cancel_token=TurnCancellationToken(2)):
                pass
        assert post_calls == 1
    finally:
        await client_post.aclose()

    # Cancel during retryable failure backoff must not trigger a second attempt.
    cancel_calls = 0
    cancel_token = TurnCancellationToken(3)

    def _cancel_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        cancel_calls += 1
        cancel_token.cancel("user_cancelled")
        return httpx.Response(503, text="temporary")

    client_cancel = httpx.AsyncClient(transport=httpx.MockTransport(_cancel_handler))
    s_cancel = OpenAICompatibleResponseStreamer(
        api_key="sk-test-1234",
        http_client=client_cancel,
        retry_policy=retry_policy,
        sleep_fn=_noop_sleep,
    )
    try:
        async for _ in s_cancel.stream_response(_make_request(), cancel_token=cancel_token):
            pass
        assert cancel_calls == 1
    finally:
        await client_cancel.aclose()


@pytest.mark.asyncio
async def test_coordinator_sync_stream_response_raise_and_cancel_before_error() -> None:
    from contextlib import asynccontextmanager
    from app.contracts.agent_contracts import AgentOutput, ExtractedEntities
    from app.contracts.session_contracts import SessionState
    from app.orchestrator.graph import OrchestratorGraph
    from app.orchestrator.intent_classifier import IntentClassification
    from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
    from app.services.streaming.stt.events import STTTranscriptHandoff

    class _CASStore:
        def __init__(self, state: SessionState) -> None:
            self._data = {state.session_id: state.model_copy(deep=True)}
            self._lock = asyncio.Lock()

        @asynccontextmanager
        async def session_lock(self, _sid: str, **_kw: Any):
            async with self._lock:
                yield

        async def get_session(self, sid: str) -> SessionState | None:
            rec = self._data.get(sid)
            return rec.model_copy(deep=True) if rec is not None else None

        async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
            session.state_version = expected_version + 1
            self._data[session.session_id] = session.model_copy(deep=True)

    class _StubClassifier:
        async def classify(self, _transcript: str, _state: SessionState) -> IntentClassification:
            return IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-2002"),
            )

    class _StubOrderAgent:
        async def execute(self, _req: Any) -> AgentOutput:
            return AgentOutput(
                agent_name="order_agent",
                action_performed="track",
                status="success",
                customer_response="Order ORD-2002 is packed.",
                structured_data={"order_id": "ORD-2002", "status": "packed"},
            )

    class _SyncRaisingLLM:
        provider_name = "sync_fail"
        model_name = "sync-fail-model"
        is_configured = True
        capabilities = MockResponseStreamer().capabilities

        def stream_response(self, _request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken):
            raise RuntimeError("sync boom before generator creation")

    class _CancelThenErrorLLM:
        provider_name = "cancel_err"
        model_name = "cancel-err-model"
        is_configured = True
        capabilities = MockResponseStreamer().capabilities

        async def stream_response(self, _request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken):
            cancel_token.cancel("barge_in")
            raise StreamingLLMError("llm_provider_error", "interrupted by cancel", retryable=True)
            yield  # pragma: no cover

    sid = "sess-coord-l1-m5"
    store = _CASStore(SessionState(session_id=sid))
    settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=False)
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(),  # type: ignore[arg-type]
        settings=settings,
        agents={"order": _StubOrderAgent()},  # type: ignore[dict-item]
    )
    circ = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    router = LLMProviderRouter(
        providers={"sync_fail": _SyncRaisingLLM(), "cancel_err": _CancelThenErrorLLM()},  # type: ignore[dict-item]
        default_provider="sync_fail",
        circuit_registry=circ,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=graph,
        llm_router=router,
        circuit_registry=circ,
        settings=settings,
    )
    ws = _FakeWebSocket()
    session = StreamingSession(
        session_id=sid,
        websocket=ws,
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        llm_router=router,
        circuit_registry=circ,
        response_coordinator=coord,
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        # L1: synchronous stream_response() raise leaves provider_gen=None; must fall back without AttributeError.
        tok1 = session.begin_response_generation(turn_id="turn-1", response_id="resp-1")
        handoff1 = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-1",
            generation_id=tok1.generation_id,
            provider="mock",
            mode="streaming",
            text="Where is ORD-2002?",
            is_valid=True,
            language="en",
            duration_seconds=0.5,
            stt_ms=5.0,
        )
        await coord.handle_transcript_handoff(
            session=session, handoff=handoff1, response_id="resp-1", token=tok1
        )
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        t1_msgs = [json.loads(t) for t in ws.sent_text]
        t1_end = next(m for m in t1_msgs if m["type"] == "llm.response_end")
        assert t1_end["payload"]["fallback_used"] is True
        assert t1_end["payload"]["fallback_reason"] == "llm_provider_error"

        # M5: cancelling token before StreamingLLMError must NOT trip LLM circuit breaker.
        ws.sent_text.clear()
        session._llm_route = router.resolve(requested_provider="cancel_err")
        tok2 = session.begin_response_generation(turn_id="turn-2", response_id="resp-2")
        handoff2 = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-2",
            generation_id=tok2.generation_id,
            provider="mock",
            mode="streaming",
            text="Where is ORD-2002?",
            is_valid=True,
            language="en",
            duration_seconds=0.5,
            stt_ms=5.0,
        )
        await coord.handle_transcript_handoff(
            session=session, handoff=handoff2, response_id="resp-2", token=tok2
        )
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        # Circuit must still be closed (acquire_permit succeeds without ProviderCircuitOpenError).
        permit = circ.acquire_permit("llm", "cancel_err")
        permit.release()
    finally:
        await session.cleanup()


@pytest.mark.asyncio
async def test_external_task_cancel_propagates_when_cancel_token_not_cancelled() -> None:
    """M28-IMPL-R2-L5: external task cancellation must propagate instead of silently returning."""
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def _slow_handler(_request: httpx.Request) -> httpx.Response:
        entered.set()
        await gate.wait()
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"data: [DONE]\n\n")

    client = httpx.AsyncClient(transport=httpx.MockTransport(_slow_handler))
    streamer = OpenAICompatibleResponseStreamer(api_key="sk-test-1234", http_client=client)
    try:
        token = TurnCancellationToken(generation_id=1)

        async def _consume() -> list[str]:
            return [d.text async for d in streamer.stream_response(_make_request(), cancel_token=token)]

        task = asyncio.create_task(_consume())
        await asyncio.wait_for(entered.wait(), timeout=1.0)
        assert token.is_cancelled is False
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        gate.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_tier1_deterministic_turn_does_not_report_llm_fallback_when_circuit_open() -> None:
    """M28-IMPL-R2-L4: Tier 1 deterministic turn reports fallback_used=False even with open LLM circuit."""
    from contextlib import asynccontextmanager
    from app.contracts.session_contracts import SessionState
    from app.orchestrator.graph import OrchestratorGraph
    from app.orchestrator.intent_classifier import IntentClassification
    from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
    from app.services.streaming.stt.events import STTTranscriptHandoff

    class _CASStore:
        def __init__(self, state: SessionState) -> None:
            self._data = {state.session_id: state.model_copy(deep=True)}
            self._lock = asyncio.Lock()

        @asynccontextmanager
        async def session_lock(self, _sid: str, **_kw: Any):
            async with self._lock:
                yield

        async def get_session(self, sid: str) -> SessionState | None:
            rec = self._data.get(sid)
            return rec.model_copy(deep=True) if rec is not None else None

        async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
            session.state_version = expected_version + 1
            self._data[session.session_id] = session.model_copy(deep=True)

        async def delete_session(self, sid: str) -> None:
            self._data.pop(sid, None)

    class _GreetingClassifier:
        async def classify(self, _transcript: str, _state: SessionState) -> IntentClassification:
            return IntentClassification(intent="goodbye", confidence=0.99)

    sid = "sess-tier1-r2-l4"
    store = _CASStore(SessionState(session_id=sid))
    settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=False)
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_GreetingClassifier(),  # type: ignore[arg-type]
        settings=settings,
        agents={},
    )
    circ = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    mock_llm = MockResponseStreamer(model_name="mock-tier1")
    router = LLMProviderRouter(
        providers={"mock": mock_llm},
        default_provider="mock",
        circuit_registry=circ,
    )
    p = circ.acquire_permit("llm", "mock")
    p.record_failure(
        NormalizedProviderError(
            layer="llm",
            provider="mock",
            category="transient_upstream",
            code="llm_provider_error",
            message="down",
            retryable=True,
        )
    )
    coord = StreamingResponseCoordinator(
        orchestrator=graph,
        llm_router=router,
        circuit_registry=circ,
        settings=settings,
    )
    ws = _FakeWebSocket()
    session = StreamingSession(
        session_id=sid,
        websocket=ws,
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        llm_router=router,
        circuit_registry=circ,
        response_coordinator=coord,
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        tok = session.begin_response_generation(turn_id="turn-1", response_id="resp-1")
        handoff = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-1",
            generation_id=tok.generation_id,
            provider="mock",
            mode="streaming",
            text="hello",
            is_valid=True,
            language="en",
            duration_seconds=0.4,
            stt_ms=4.0,
        )
        await coord.handle_transcript_handoff(
            session=session, handoff=handoff, response_id="resp-1", token=tok
        )
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        msgs = [json.loads(t) for t in ws.sent_text]
        start_msg = next(m for m in msgs if m["type"] == "llm.response_start")
        end_msg = next(m for m in msgs if m["type"] == "llm.response_end")
        assert start_msg["payload"]["mode"] == "deterministic"
        assert end_msg["payload"]["fallback_used"] is False
        assert "fallback_reason" not in end_msg["payload"]
    finally:
        await session.cleanup()


@pytest.mark.asyncio
async def test_iter_bounded_sse_lines_expired_overall_budget_codes() -> None:
    """M28-IMPL-R3-L4: rem_overall <= 0 maps to llm_first_token_timeout pre-token, llm_stream_timeout post-token."""
    import time
    from app.services.streaming.providers.resilience import TimeoutBudget

    streamer = OpenAICompatibleResponseStreamer(api_key="sk-test-1234")
    resp = httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"data: {}\n\n")
    now = [0.0]
    expired_budget = TimeoutBudget(
        connect_seconds=1.0,
        first_event_seconds=1.0,
        overall_seconds=1.0,
        clock=lambda: now[0],
    )
    now[0] = 10.0
    first_deadline = time.perf_counter() + 10.0

    with pytest.raises(StreamingLLMError) as exc_pre:
        async for _ in streamer._iter_bounded_sse_lines(
            resp,
            cancel_token=TurnCancellationToken(1),
            budget=expired_budget,
            first_token_deadline=first_deadline,
            first_token_seen_ref=[False],
        ):
            pass
    assert exc_pre.value.code == "llm_first_token_timeout"
    assert exc_pre.value.retryable is True

    resp2 = httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"data: {}\n\n")
    with pytest.raises(StreamingLLMError) as exc_post:
        async for _ in streamer._iter_bounded_sse_lines(
            resp2,
            cancel_token=TurnCancellationToken(2),
            budget=expired_budget,
            first_token_deadline=first_deadline,
            first_token_seen_ref=[True],
        ):
            pass
    assert exc_post.value.code == "llm_stream_timeout"
    assert exc_post.value.retryable is False
