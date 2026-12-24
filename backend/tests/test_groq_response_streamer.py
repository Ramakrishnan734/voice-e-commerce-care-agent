"""Gate 2C unit tests for GroqResponseStreamer SSE parsing, errors, timeouts, and mocks."""

import asyncio
from collections.abc import AsyncIterator
import json
import time

import httpx
import pytest

from app.core.live_provider_gate import require_live_provider
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.events import StreamingLLMError
from app.services.streaming.llm.groq_streamer import GroqResponseStreamer, parse_sse_data_line
from app.services.streaming.llm.grounding import GroundedStreamRequest, GroundingContext
from app.services.streaming.llm.mock_streamer import MockResponseStreamer


def _sample_request() -> GroundedStreamRequest:
    ctx = GroundingContext(
        intent="order",
        action_performed="track",
        status="success",
        authoritative_summary="Order ORD-1001 is shipped.",
        verified_facts={"order_id": "ORD-1001", "status": "shipped"},
        sanitized_transcript="Where is ORD-1001?",
        is_authenticated=False,
    )
    return GroundedStreamRequest(
        system_prompt="Be concise and grounded.",
        user_prompt="Track ORD-1001.",
        context=ctx,
    )


class _AsyncChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], *, delay_seconds: float = 0.0) -> None:
        self._chunks = chunks
        self._delay_seconds = delay_seconds
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            if self._delay_seconds > 0:
                await asyncio.sleep(self._delay_seconds)
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_parse_sse_edge_cases() -> None:
    assert parse_sse_data_line("") is None
    assert parse_sse_data_line(": keep-alive\r\n") is None
    assert parse_sse_data_line("event: message\n") is None
    assert parse_sse_data_line("data: [DONE]\r\n") == "[DONE]"
    assert parse_sse_data_line('data:{"choices":[]}\r\n') == {"choices": []}
    with pytest.raises(StreamingLLMError) as exc_info:
        parse_sse_data_line("data: {not-json")
    assert exc_info.value.code == "llm_invalid_sse"
    with pytest.raises(StreamingLLMError) as exc_err:
        parse_sse_data_line('data: {"error":{"message":"boom"}}')
    assert exc_err.value.code == "llm_provider_error"


@pytest.mark.asyncio
async def test_groq_streamer_sse_happy_path_and_zero_tools_payload() -> None:
    seen_bodies: list[dict] = []
    stream_body = _AsyncChunkStream(
        [
            b": keep-alive\r\n\r\n",
            b'data: {"choices":[{"delta":{"role":"assistant"},"finish_reason":null}]}\r\n\r\n',
            b'data: {"choices":[{"delta":{"content":null},"finish_reason":null}]}\r\n\r\n',
            b'data:{"choices":[{"delta":{"content":"Order "},"finish_reason":null}]}\r\n\r\n',
            b'data: {"choices":[{"delta":{"content":"ORD-1001 "},"finish_reason":null}]}\r\n\r\n',
            b'data: {"choices":[{"delta":{"content":"is shipped."},"finish_reason":"stop"}]}\r\n\r\n',
            b"data: [DONE]\r\n\r\n",
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, stream=stream_body, headers={"content-type": "text/event-stream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        streamer = GroqResponseStreamer(
            api_key="gsk_test_fake_key_for_mock_only",
            model="llama-3.1-8b-instant",
            http_client=client,
        )
        tok = TurnCancellationToken(generation_id=1)
        deltas = [d async for d in streamer.stream_response(_sample_request(), cancel_token=tok)]
        await streamer.close()
        assert not client.is_closed  # externally injected client must not be closed

    assert "".join(d.text for d in deltas) == "Order ORD-1001 is shipped."
    assert deltas[-1].finish_reason == "stop"
    assert stream_body.closed is True
    assert len(seen_bodies) == 1
    body = seen_bodies[0]
    assert body["stream"] is True
    assert body["model"] == "llama-3.1-8b-instant"
    for forbidden in ("tools", "tool_choice", "functions", "function_call"):
        assert forbidden not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code,expected_code,expected_retryable",
    [
        (401, "llm_auth_error", False),
        (403, "llm_auth_error", False),
        (429, "llm_rate_limited", True),
        (500, "llm_provider_error", True),
        (503, "llm_provider_error", True),
        (400, "llm_provider_error", False),
    ],
)
async def test_groq_streamer_http_status_mapping(
    status_code: int,
    expected_code: str,
    expected_retryable: bool,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": "upstream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        streamer = GroqResponseStreamer(
            api_key="gsk_test_fake_key_for_mock_only",
            http_client=client,
        )
        with pytest.raises(StreamingLLMError) as exc_info:
            async for _ in streamer.stream_response(
                _sample_request(), cancel_token=TurnCancellationToken(generation_id=1)
            ):
                pass
    assert exc_info.value.code == expected_code
    assert exc_info.value.retryable is expected_retryable
    assert exc_info.value.status_code == status_code


@pytest.mark.asyncio
async def test_groq_streamer_unconfigured_makes_zero_http_calls() -> None:
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for bad_key in (None, "", "your_groq_api_key_here"):
            streamer = GroqResponseStreamer(api_key=bad_key, http_client=client)
            assert streamer.is_configured is False
            with pytest.raises(StreamingLLMError) as exc_info:
                async for _ in streamer.stream_response(
                    _sample_request(), cancel_token=TurnCancellationToken(generation_id=1)
                ):
                    pass
            assert exc_info.value.code == "llm_not_configured"
    assert called is False


@pytest.mark.asyncio
async def test_groq_streamer_first_token_and_overall_timeouts() -> None:
    slow_first = _AsyncChunkStream(
        [b'data: {"choices":[{"delta":{"content":"late"}}]}\r\n\r\n'],
        delay_seconds=0.4,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=slow_first))
    ) as client:
        streamer = GroqResponseStreamer(
            api_key="gsk_test_fake_key_for_mock_only",
            first_token_timeout_seconds=0.05,
            overall_timeout_seconds=1.0,
            http_client=client,
        )
        with pytest.raises(StreamingLLMError) as exc_info:
            async for _ in streamer.stream_response(
                _sample_request(), cancel_token=TurnCancellationToken(generation_id=1)
            ):
                pass
        assert exc_info.value.code == "llm_first_token_timeout"
        assert slow_first.closed is True

    slow_overall = _AsyncChunkStream(
        [
            b'data: {"choices":[{"delta":{"content":"Hi "}}]}\r\n\r\n',
            b'data: {"choices":[{"delta":{"content":"there"}}]}\r\n\r\n',
        ],
        delay_seconds=0.12,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=slow_overall))
    ) as client:
        streamer = GroqResponseStreamer(
            api_key="gsk_test_fake_key_for_mock_only",
            first_token_timeout_seconds=0.5,
            overall_timeout_seconds=0.18,
            http_client=client,
        )
        got = []
        with pytest.raises(StreamingLLMError) as exc_info:
            async for d in streamer.stream_response(
                _sample_request(), cancel_token=TurnCancellationToken(generation_id=1)
            ):
                got.append(d.text)
        assert got == ["Hi "]
        assert exc_info.value.code == "llm_stream_timeout"
        assert slow_overall.closed is True


@pytest.mark.asyncio
async def test_groq_streamer_cancellation_closes_stream_quickly() -> None:
    class _HangingAfterFirst(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'data: {"choices":[{"delta":{"content":"One "}}]}\r\n\r\n'
            await asyncio.sleep(5.0)

        async def aclose(self) -> None:
            self.closed = True

    hanging = _HangingAfterFirst()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=hanging))
    ) as client:
        streamer = GroqResponseStreamer(
            api_key="gsk_test_fake_key_for_mock_only",
            http_client=client,
        )
        tok = TurnCancellationToken(generation_id=1)
        got = []

        async def _cancel_soon() -> None:
            await asyncio.sleep(0.03)
            tok.cancel("user_stop")

        cancel_task = asyncio.create_task(_cancel_soon())
        t0 = time.perf_counter()
        async for d in streamer.stream_response(_sample_request(), cancel_token=tok):
            got.append(d.text)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        await cancel_task

    assert got == ["One "]
    assert hanging.closed is True
    assert elapsed_ms < 500.0


@pytest.mark.asyncio
async def test_mock_streamer_modes() -> None:
    mock = MockResponseStreamer(
        tokens=["Hello ", "world"],
        inject_think_prefix="<think>hidden</think>",
    )
    tok = TurnCancellationToken(generation_id=1)
    chunks = [d.text async for d in mock.stream_response(_sample_request(), cancel_token=tok)]
    assert chunks == ["<think>hidden</think>", "Hello ", "world"]
    assert len(mock.calls) == 1

    failing = MockResponseStreamer(tokens=["a", "b"], fail_after_tokens=1, error_code="llm_rate_limited")
    collected = []
    with pytest.raises(StreamingLLMError) as exc_info:
        async for d in failing.stream_response(_sample_request(), cancel_token=TurnCancellationToken(1)):
            collected.append(d.text)
    assert collected == ["a"]
    assert exc_info.value.code == "llm_rate_limited"

    empty = MockResponseStreamer(emit_empty=True)
    res = [d async for d in empty.stream_response(_sample_request(), cancel_token=TurnCancellationToken(1))]
    assert len(res) == 1 and res[0].text == "" and res[0].finish_reason == "stop"
    await mock.close()
    assert mock.closed is True


class _FakeStreamCM:
    def __init__(
        self,
        aenter_impl,
        aexit_impl=None,
    ) -> None:
        self._aenter_impl = aenter_impl
        self._aexit_impl = aexit_impl
        self.enter_done = False
        self.exit_calls = 0
        self.exit_done = asyncio.Event()

    async def __aenter__(self):
        try:
            return await self._aenter_impl()
        finally:
            self.enter_done = True

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self.exit_calls += 1
        try:
            if self._aexit_impl is not None:
                await self._aexit_impl()
        finally:
            self.exit_done.set()


class _FakeStreamClient:
    def __init__(self, cm: _FakeStreamCM) -> None:
        self._cm = cm

    def stream(self, *_args, **_kwargs) -> _FakeStreamCM:
        return self._cm


@pytest.mark.asyncio
async def test_groq_streamer_cancel_while_aenter_pending() -> None:
    aenter_started = asyncio.Event()
    aenter_cancelled = asyncio.Event()

    async def _aenter():
        aenter_started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            aenter_cancelled.set()
            raise

    cm = _FakeStreamCM(_aenter)
    streamer = GroqResponseStreamer(
        api_key="gsk_test_fake_key_for_mock_only",
        connect_timeout_seconds=1.0,
        http_client=_FakeStreamClient(cm),  # type: ignore[arg-type]
    )
    tok = TurnCancellationToken(generation_id=1)

    async def _consume() -> list[str]:
        return [d.text async for d in streamer.stream_response(_sample_request(), cancel_token=tok)]

    task = asyncio.create_task(_consume())
    await asyncio.wait_for(aenter_started.wait(), timeout=1.0)
    tok.cancel("user_stop")
    got = await asyncio.wait_for(task, timeout=1.0)

    assert got == []
    assert aenter_cancelled.is_set()
    assert cm.enter_done is True
    assert cm.exit_calls == 0


@pytest.mark.asyncio
async def test_groq_streamer_same_tick_aenter_completion_and_cancel_closes_stream() -> None:
    aenter_started = asyncio.Event()
    release_enter = asyncio.Event()
    body = _AsyncChunkStream([])

    async def _aenter():
        aenter_started.set()
        try:
            await release_enter.wait()
        except asyncio.CancelledError:
            # Simulate stream entry completing right as cancellation hits.
            return httpx.Response(200, stream=body)
        return httpx.Response(200, stream=body)

    cm = _FakeStreamCM(_aenter)
    streamer = GroqResponseStreamer(
        api_key="gsk_test_fake_key_for_mock_only",
        connect_timeout_seconds=1.0,
        http_client=_FakeStreamClient(cm),  # type: ignore[arg-type]
    )
    tok = TurnCancellationToken(generation_id=1)

    async def _consume() -> list[str]:
        return [d.text async for d in streamer.stream_response(_sample_request(), cancel_token=tok)]

    task = asyncio.create_task(_consume())
    await asyncio.wait_for(aenter_started.wait(), timeout=1.0)
    # Trigger completion and cancel on the exact same event-loop turn.
    release_enter.set()
    tok.cancel("user_stop")
    got = await asyncio.wait_for(task, timeout=1.0)

    assert got == []
    assert cm.enter_done is True
    assert cm.exit_calls == 1
    assert cm.exit_done.is_set()


@pytest.mark.asyncio
async def test_groq_streamer_external_task_cancel_during_aenter_unwind_completes_cleanup() -> None:
    aenter_started = asyncio.Event()
    enter_unwind_started = asyncio.Event()
    allow_enter_finish = asyncio.Event()
    exit_started = asyncio.Event()
    allow_exit_finish = asyncio.Event()
    body = _AsyncChunkStream([])

    async def _aenter():
        aenter_started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            enter_unwind_started.set()
            await allow_enter_finish.wait()
            return httpx.Response(200, stream=body)
        return httpx.Response(200, stream=body)

    async def _aexit():
        exit_started.set()
        await allow_exit_finish.wait()

    cm = _FakeStreamCM(_aenter, _aexit)
    streamer = GroqResponseStreamer(
        api_key="gsk_test_fake_key_for_mock_only",
        connect_timeout_seconds=1.0,
        http_client=_FakeStreamClient(cm),  # type: ignore[arg-type]
    )
    tok = TurnCancellationToken(generation_id=1)

    async def _consume() -> list[str]:
        return [d.text async for d in streamer.stream_response(_sample_request(), cancel_token=tok)]

    task = asyncio.create_task(_consume())
    await asyncio.wait_for(aenter_started.wait(), timeout=1.0)
    # 1st external cancel while __aenter__ is pending.
    task.cancel()
    await asyncio.wait_for(enter_unwind_started.wait(), timeout=1.0)
    # 2nd external cancel while __aenter__ is unwinding MUST NOT abandon cleanup.
    task.cancel()
    await asyncio.sleep(0.02)
    assert not task.done()
    allow_enter_finish.set()
    # 3rd external cancel while __aexit__ is unwinding MUST NOT abandon close.
    await asyncio.wait_for(exit_started.wait(), timeout=1.0)
    task.cancel()
    await asyncio.sleep(0.02)
    assert not task.done()
    allow_exit_finish.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)

    assert cm.enter_done is True
    assert cm.exit_calls == 1
    assert cm.exit_done.is_set()


@pytest.mark.asyncio
async def test_groq_streamer_normal_return_then_external_cancel_during_aexit_propagates() -> None:
    exit_started = asyncio.Event()
    allow_exit_finish = asyncio.Event()
    body = _AsyncChunkStream([])

    async def _aenter():
        return httpx.Response(200, stream=body)

    async def _aexit():
        exit_started.set()
        await allow_exit_finish.wait()

    cm = _FakeStreamCM(_aenter, _aexit)
    streamer = GroqResponseStreamer(
        api_key="gsk_test_fake_key_for_mock_only",
        connect_timeout_seconds=1.0,
        http_client=_FakeStreamClient(cm),  # type: ignore[arg-type]
    )
    tok = TurnCancellationToken(generation_id=1)

    async def _consume() -> list[str]:
        return [d.text async for d in streamer.stream_response(_sample_request(), cancel_token=tok)]

    task = asyncio.create_task(_consume())
    await asyncio.wait_for(exit_started.wait(), timeout=1.0)
    task.cancel()
    await asyncio.sleep(0.02)
    assert not task.done()
    allow_exit_finish.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)

    assert cm.exit_calls == 1
    assert cm.exit_done.is_set()


@pytest.mark.asyncio
async def test_groq_streamer_uncooperative_aenter_cleanup_is_bounded() -> None:
    aenter_started = asyncio.Event()
    allow_late_enter = asyncio.Event()
    body = _AsyncChunkStream([])

    async def _aenter():
        aenter_started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            await allow_late_enter.wait()
            return httpx.Response(200, stream=body)
        return httpx.Response(200, stream=body)

    cm = _FakeStreamCM(_aenter)
    streamer = GroqResponseStreamer(
        api_key="gsk_test_fake_key_for_mock_only",
        connect_timeout_seconds=0.2,
        http_client=_FakeStreamClient(cm),  # type: ignore[arg-type]
    )
    tok = TurnCancellationToken(generation_id=1)

    async def _consume() -> list[str]:
        return [d.text async for d in streamer.stream_response(_sample_request(), cancel_token=tok)]

    task = asyncio.create_task(_consume())
    try:
        await asyncio.wait_for(aenter_started.wait(), timeout=1.0)
        t0 = time.perf_counter()
        tok.cancel("user_stop")
        got = await asyncio.wait_for(task, timeout=1.0)
        elapsed = time.perf_counter() - t0
        assert got == []
        assert elapsed < 0.8
        assert cm.enter_done is False
        assert cm.exit_calls == 0
    finally:
        if not task.done():
            task.cancel()
        allow_late_enter.set()
        await asyncio.wait_for(cm.exit_done.wait(), timeout=1.0)
        await asyncio.sleep(0)

    assert cm.enter_done is True
    assert cm.exit_calls == 1


@pytest.mark.asyncio
async def test_groq_response_streamer_live_smoke() -> None:
    require_live_provider(provider_name="groq", api_key_env_var="GROQ_API_KEY")
    import os

    streamer = GroqResponseStreamer(api_key=os.getenv("GROQ_API_KEY"))
    try:
        chunks = [
            d.text
            async for d in streamer.stream_response(
                _sample_request(), cancel_token=TurnCancellationToken(generation_id=1)
            )
        ]
        assert "".join(chunks).strip()
    finally:
        await streamer.close()
