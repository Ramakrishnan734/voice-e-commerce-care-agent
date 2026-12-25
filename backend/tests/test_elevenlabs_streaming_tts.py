"""Mocked WebSocket tests and kill-switch-gated smoke test for ElevenLabs streaming TTS."""

import asyncio
import base64
import json
import os
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from app.core.live_provider_gate import require_live_provider
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
)
from app.services.streaming.tts.base import TTSSessionConfig
from app.services.streaming.tts.events import (
    TTSAlignmentEvent,
    TTSAudioChunkEvent,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
)
from app.services.streaming.tts.providers.elevenlabs import (
    ElevenLabsStreamingTTSProvider,
)


class _FakeWS:
    def __init__(self, incoming: list[Any], *, recv_gate: asyncio.Event | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming = asyncio.Queue()
        for item in incoming:
            self._incoming.put_nowait(item)
        self._recv_gate = recv_gate
        self.closed = False

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> Any:
        if self._recv_gate is not None:
            await self._recv_gate.wait()
        return await self._incoming.get()

    async def close(self) -> None:
        self.closed = True


def _cfg(**overrides: Any) -> TTSSessionConfig:
    data: dict[str, Any] = {
        "session_id": "sess-el-1",
        "turn_id": "turn-001",
        "response_id": "resp-001",
        "generation_id": 1,
        "voice_id": "EXAVITQu4vr4xnSDxMaL",
        "language": "en",
        "codec": CODEC_PCM_S16LE_24K,
        "sample_rate": 24000,
        "emit_alignment": False,
    }
    data.update(overrides)
    return TTSSessionConfig(**data)


async def _collect_events(session) -> list[Any]:
    out = []
    async for ev in session.events():
        out.append(ev)
    return out


@pytest.mark.asyncio
async def test_elevenlabs_ws_protocol_headers_bos_audio_alignment_and_is_final() -> None:
    captured: dict[str, Any] = {}
    pcm1 = b"\x01\x02" * 240
    incoming = [
        json.dumps(
            {
                "audio": base64.b64encode(pcm1).decode("ascii"),
                "alignment": {
                    "chars": ["H", "i"],
                    "charStartTimesMs": [0, 40],
                    "charDurationsMs": [40, 50],
                },
            }
        ),
        json.dumps({"audio": None, "isFinal": True}),
    ]
    fake_ws = _FakeWS(incoming)

    async def _connect(url: str, **kwargs: Any) -> _FakeWS:
        captured["url"] = url
        captured["kwargs"] = kwargs
        return fake_ws

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        base_url="https://api.elevenlabs.io/v1",
        model_id="eleven_flash_v2_5",
        stream_timeout_seconds=15.0,
        ws_connect_factory=_connect,
    )
    assert CODEC_PCM_S16LE_8K not in provider.capabilities.supported_codecs
    assert set(provider.capabilities.supported_codecs) == {
        CODEC_PCM_S16LE_24K,
        CODEC_PCM_S16LE_16K,
        CODEC_MP3,
    }

    session = provider.create_session(_cfg(emit_alignment=True))
    await session.start()
    await session.send_text("Hi there.")
    await session.send_text("How can I help?")
    await session.finish_input()
    events = await _collect_events(session)
    await session.close()
    await provider.close()

    parsed_url = urlparse(captured["url"])
    qs = parse_qs(parsed_url.query)
    assert parsed_url.scheme == "wss"
    assert "/text-to-speech/EXAVITQu4vr4xnSDxMaL/stream-input" in parsed_url.path
    assert qs["model_id"] == ["eleven_flash_v2_5"]
    assert qs["output_format"] == ["pcm_24000"]
    assert qs["inactivity_timeout"] == ["20"]
    assert qs["sync_alignment"] == ["true"]
    assert "el-secret-key-test" not in captured["url"]
    assert captured["kwargs"]["additional_headers"] == {"xi-api-key": "el-secret-key-test"}
    assert captured["kwargs"]["max_size"] == 262_144

    # BOS must omit xi_api_key and send chunk_length_schedule
    bos = fake_ws.sent[0]
    assert "xi_api_key" not in bos
    assert bos["generation_config"]["chunk_length_schedule"] == [50, 90, 140, 200]
    assert fake_ws.sent[1]["try_trigger_generation"] is True
    assert fake_ws.sent[1]["flush"] is True
    assert fake_ws.sent[2]["flush"] is False
    assert fake_ws.sent[3] == {"text": ""}

    assert isinstance(events[0], TTSSessionStartedEvent)
    assert isinstance(events[1], TTSAudioChunkEvent) and events[1].audio_bytes == pcm1
    assert isinstance(events[2], TTSAlignmentEvent) and events[2].chars == ("H", "i")
    assert isinstance(events[3], TTSSessionEndEvent) and events[3].total_bytes == len(pcm1)


@pytest.mark.asyncio
async def test_elevenlabs_rejects_insecure_scheme_and_unsupported_pcm8k() -> None:
    connect_calls = 0

    async def _connect(_url: str, **_kwargs: Any) -> _FakeWS:
        nonlocal connect_calls
        connect_calls += 1
        return _FakeWS([])

    provider_http = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        base_url="http://api.elevenlabs.io/v1",
        ws_connect_factory=_connect,
    )
    s_http = provider_http.create_session(_cfg())
    await s_http.start()
    evs_http = await _collect_events(s_http)
    assert isinstance(evs_http[0], TTSErrorEvent)
    assert evs_http[0].code == "tts_protocol_error"
    assert connect_calls == 0

    provider_ok = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        ws_connect_factory=_connect,
    )
    s_8k = provider_ok.create_session(_cfg(codec=CODEC_PCM_S16LE_8K, sample_rate=8000))
    await s_8k.start()
    evs_8k = await _collect_events(s_8k)
    assert isinstance(evs_8k[0], TTSErrorEvent)
    assert evs_8k[0].code == "tts_invalid_codec"
    assert connect_calls == 0


@pytest.mark.asyncio
async def test_elevenlabs_malformed_base64_and_invalid_status_mapping() -> None:
    bad_ws = _FakeWS([json.dumps({"audio": "!!!not-base64!!!"})])

    async def _connect_bad(_url: str, **_kwargs: Any) -> _FakeWS:
        return bad_ws

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        ws_connect_factory=_connect_bad,
    )
    s_bad = provider.create_session(_cfg())
    await s_bad.start()
    evs = await _collect_events(s_bad)
    assert isinstance(evs[-1], TTSErrorEvent)
    assert evs[-1].code == "tts_protocol_error"
    await s_bad.close()

    for status, expected_code, expected_retry in (
        (401, "tts_auth_error", False),
        (403, "tts_auth_error", False),
        (429, "tts_rate_limited", True),
        (503, "tts_upstream_error", True),
    ):
        async def _fail_status(_url: str, _st=status, **_kwargs: Any):
            raise InvalidStatus(Response(_st, "err", headers={}))  # type: ignore[arg-type]

        p = ElevenLabsStreamingTTSProvider(
            api_key="el-secret-key-test",
            ws_connect_factory=_fail_status,
        )
        s = p.create_session(_cfg())
        await s.start()
        evs = await _collect_events(s)
        assert isinstance(evs[0], TTSErrorEvent)
        assert evs[0].code == expected_code
        assert evs[0].status_code == status
        assert evs[0].retryable is expected_retry


@pytest.mark.asyncio
async def test_elevenlabs_cancel_during_pending_handshake_parks_cleanup_on_provider() -> None:
    release_connect = asyncio.Event()
    late_closed = asyncio.Event()

    class _LateWS(_FakeWS):
        async def close(self) -> None:
            self.closed = True
            late_closed.set()

    async def _slow_connect(_url: str, **_kwargs: Any) -> _LateWS:
        while not release_connect.is_set():
            try:
                await release_connect.wait()
            except asyncio.CancelledError:
                continue
        return _LateWS([])

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.2,
        ws_connect_factory=_slow_connect,
    )
    token = TurnCancellationToken(generation_id=1)
    session = provider.create_session(_cfg(), cancel_token=token)
    start_task = asyncio.create_task(session.start())
    await asyncio.sleep(0.03)
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    # Pending handshake task is parked on provider._cleanup_tasks and late WS is closed once done.
    assert len(provider._cleanup_tasks) >= 1
    release_connect.set()
    await asyncio.wait_for(late_closed.wait(), timeout=1.0)
    await provider.close()
    assert len(provider._cleanup_tasks) == 0


@pytest.mark.asyncio
async def test_elevenlabs_first_audio_timeout_after_send_text() -> None:
    gate = asyncio.Event()
    ws = _FakeWS([], recv_gate=gate)

    async def _connect(_url: str, **_kwargs: Any) -> _FakeWS:
        return ws

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        first_audio_timeout_seconds=0.1,
        stream_timeout_seconds=2.0,
        ws_connect_factory=_connect,
    )
    session = provider.create_session(_cfg())
    await session.start()
    await session.send_text("Hello world.")
    events = await _collect_events(session)
    assert isinstance(events[-1], TTSErrorEvent)
    assert events[-1].code == "tts_first_audio_timeout"
    gate.set()
    await session.close()


@pytest.mark.asyncio
async def test_elevenlabs_streaming_tts_live_smoke() -> None:
    """Opt-in live smoke test; strictly blocked unless ENABLE_LIVE_PROVIDER_TESTS=true."""
    require_live_provider(
        provider_name="elevenlabs",
        api_key_env_var="ELEVENLABS_API_KEY",
    )
    # Import and instantiate ONLY after kill-switch passes (zero instantiation when disabled).
    from app.services.streaming.tts.providers.elevenlabs import (
        ElevenLabsStreamingTTSProvider as LiveProvider,
    )

    provider = LiveProvider(api_key=os.getenv("ELEVENLABS_API_KEY"))
    session = provider.create_session(_cfg())
    try:
        await session.start()
        await session.send_text("Hello from VoiceCare.")
        await session.finish_input()
        got_audio = False
        async for ev in session.events():
            if isinstance(ev, TTSAudioChunkEvent) and ev.audio_bytes:
                got_audio = True
        assert got_audio is True
    finally:
        await session.close()
        await provider.close()


@pytest.mark.asyncio
async def test_elevenlabs_h1_cancel_respects_outer_timeout_with_hanging_recv_and_close() -> None:
    import time

    entered_recv = asyncio.Event()
    close_entered = asyncio.Event()
    release_recv = asyncio.Event()
    release_close = asyncio.Event()

    class _HangingWS(_FakeWS):
        async def recv(self) -> Any:
            entered_recv.set()
            while not release_recv.is_set():
                try:
                    await release_recv.wait()
                except asyncio.CancelledError:
                    continue
            return json.dumps({"audio": None, "isFinal": True})

        async def close(self) -> None:
            close_entered.set()
            while not release_close.is_set():
                try:
                    await release_close.wait()
                except asyncio.CancelledError:
                    continue
            self.closed = True

    ws = _HangingWS([])

    async def _connect(_url: str, **_kwargs: Any) -> _HangingWS:
        return ws

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=1.0,
        stream_timeout_seconds=10.0,
        ws_connect_factory=_connect,
    )
    session = provider.create_session(_cfg())
    await session.start()
    await entered_recv.wait()

    t0 = time.perf_counter()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(session.cancel("outer_timeout"), timeout=0.15)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5
    await asyncio.wait_for(close_entered.wait(), timeout=0.5)
    assert len(provider._cleanup_tasks) >= 1

    release_recv.set()
    release_close.set()
    await provider.close()
    assert ws.closed is True
    assert len(provider._cleanup_tasks) == 0


@pytest.mark.asyncio
async def test_elevenlabs_g3_h1_instant_close_zero_budget_and_idempotent_calls() -> None:
    entered_recv = asyncio.Event()
    release_recv = asyncio.Event()

    class _InstantCloseWS(_FakeWS):
        def __init__(self) -> None:
            super().__init__([])
            self.close_calls = 0

        async def recv(self) -> Any:
            entered_recv.set()
            while not release_recv.is_set():
                try:
                    await release_recv.wait()
                except asyncio.CancelledError:
                    continue
            return json.dumps({"audio": None, "isFinal": True})

        async def close(self) -> None:
            self.close_calls += 1
            self.closed = True

    # Case 1: outer timeout during recv wait still closes instant WS once detached
    ws1 = _InstantCloseWS()

    async def _c1(_url: str, **_kwargs: Any) -> _InstantCloseWS:
        return ws1

    p1 = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.5,
        ws_connect_factory=_c1,
    )
    s1 = p1.create_session(_cfg())
    await s1.start()
    await entered_recv.wait()
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(s1.cancel("outer"), timeout=0.02)
        await asyncio.sleep(0.03)
        assert ws1.closed is True
        assert ws1.close_calls == 1
    finally:
        release_recv.set()
        await p1.close()
    assert len(p1._cleanup_tasks) == 0

    # Case 2: _close_ws_bounded(0.0) and concurrent cancel/close still enter close exactly once
    ws2 = _InstantCloseWS()

    async def _c2(_url: str, **_kwargs: Any) -> _InstantCloseWS:
        return ws2

    p2 = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.5,
        ws_connect_factory=_c2,
    )
    s2 = p2.create_session(_cfg())
    await s2.start()
    await s2._close_ws_bounded(0.0)
    await asyncio.gather(s2.cancel("dup1"), s2.cancel("dup2"), s2.close())
    await p2.close()
    assert ws2.closed is True
    assert ws2.close_calls == 1
    assert len(p2._cleanup_tasks) == 0


@pytest.mark.asyncio
async def test_elevenlabs_g3_h2_first_audio_timeout_races_and_coordinator_order() -> None:
    import time

    # Case 1: coordinator scheduling order (start -> create_task(send_text) -> events)
    class _StalledAfterSendWS(_FakeWS):
        async def recv(self) -> Any:
            await asyncio.sleep(5.0)

    async def _c_stall(_url: str, **_kwargs: Any) -> _StalledAfterSendWS:
        return _StalledAfterSendWS([])

    p_stall = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        first_audio_timeout_seconds=0.12,
        stream_timeout_seconds=1.2,
        ws_connect_factory=_c_stall,
    )
    s_stall = p_stall.create_session(_cfg())
    await s_stall.start()
    t0 = time.perf_counter()
    sender = asyncio.create_task(s_stall.send_text("Hello world."))
    evs = await _collect_events(s_stall)
    elapsed = time.perf_counter() - t0
    await sender
    await s_stall.close()
    await p_stall.close()
    assert isinstance(evs[-1], TTSErrorEvent)
    assert evs[-1].code == "tts_first_audio_timeout"
    assert elapsed < 0.6

    # Case 2: first audio arrives within deadline
    pcm = b"\x01\x02" * 80
    ok_ws = _FakeWS(
        [
            json.dumps({"audio": base64.b64encode(pcm).decode("ascii")}),
            json.dumps({"audio": None, "isFinal": True}),
        ]
    )

    async def _c_ok(_url: str, **_kwargs: Any) -> _FakeWS:
        return ok_ws

    p_ok = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        first_audio_timeout_seconds=0.5,
        stream_timeout_seconds=2.0,
        ws_connect_factory=_c_ok,
    )
    s_ok = p_ok.create_session(_cfg())
    await s_ok.start()
    await s_ok.send_text("Hi.")
    ok_evs = await _collect_events(s_ok)
    await s_ok.close()
    await p_ok.close()
    assert isinstance(ok_evs[-1], TTSSessionEndEvent)

    # Case 3: first_text_sent_event already set before _recv_loop enters race
    ws_preset = _StalledAfterSendWS([])

    async def _c_preset(_url: str, **_kwargs: Any) -> _StalledAfterSendWS:
        return ws_preset

    p_preset = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        first_audio_timeout_seconds=0.1,
        stream_timeout_seconds=1.2,
        ws_connect_factory=_c_preset,
    )
    s_preset = p_preset.create_session(_cfg())
    await s_preset.start()
    s_preset._first_text_sent_at = time.perf_counter()
    s_preset._first_text_sent_event.set()
    t1 = time.perf_counter()
    preset_evs = await _collect_events(s_preset)
    elapsed_preset = time.perf_counter() - t1
    await s_preset.close()
    await p_preset.close()
    assert isinstance(preset_evs[-1], TTSErrorEvent)
    assert preset_evs[-1].code == "tts_first_audio_timeout"
    assert elapsed_preset < 0.5

    # Case 4: overall stream_timeout shorter than first_audio_timeout
    p_short = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        first_audio_timeout_seconds=1.2,
        stream_timeout_seconds=0.12,
        ws_connect_factory=_c_stall,
    )
    s_short = p_short.create_session(_cfg())
    await s_short.start()
    await s_short.send_text("Hi.")
    short_evs = await _collect_events(s_short)
    await s_short.close()
    await p_short.close()
    assert isinstance(short_evs[-1], TTSErrorEvent)
    assert short_evs[-1].code == "tts_stream_timeout"

    # Case 5: cancel while waiting for first text leaves zero tasks
    p_wait = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        first_audio_timeout_seconds=1.0,
        stream_timeout_seconds=5.0,
        ws_connect_factory=_c_stall,
    )
    s_wait = p_wait.create_session(_cfg())
    await s_wait.start()
    await asyncio.sleep(0.02)
    await s_wait.cancel("stop_before_text")
    await p_wait.close()
    assert len(p_wait._cleanup_tasks) == 0


@pytest.mark.asyncio
async def test_elevenlabs_m1_cm_late_exit_and_same_tick_timeout_close() -> None:
    release_cm = asyncio.Event()
    cm_exited = asyncio.Event()

    class _SlowCM:
        def __init__(self) -> None:
            self.ws = _FakeWS([])

        async def __aenter__(self) -> _FakeWS:
            while not release_cm.is_set():
                try:
                    await release_cm.wait()
                except asyncio.CancelledError:
                    continue
            return self.ws

        async def __aexit__(self, *_exc: Any) -> None:
            cm_exited.set()
            await self.ws.close()

    cm = _SlowCM()
    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.2,
        ws_connect_factory=lambda _url, **_kw: cm,
    )
    session = provider.create_session(_cfg())
    start_task = asyncio.create_task(session.start())
    await asyncio.sleep(0.03)
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    assert len(provider._cleanup_tasks) >= 1
    release_cm.set()
    await asyncio.wait_for(cm_exited.wait(), timeout=1.0)
    await provider.close()
    assert cm.ws.closed is True

    # Same-tick connect completion + timeout must still close the returned WS cleanly.
    timeout_ws = _FakeWS([])

    class _LateReturningWS:
        async def __aenter__(self) -> _FakeWS:
            try:
                await asyncio.sleep(0.08)
            except asyncio.CancelledError:
                return timeout_ws
            return timeout_ws

        async def __aexit__(self, *_exc: Any) -> None:
            await timeout_ws.close()

    provider2 = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.05,
        ws_connect_factory=lambda _url, **_kw: _LateReturningWS(),
    )
    s2 = provider2.create_session(_cfg())
    await s2.start()
    evs = await _collect_events(s2)
    await provider2.close()
    assert isinstance(evs[0], TTSErrorEvent)
    assert evs[0].code == "tts_connect_timeout"
    assert timeout_ws.closed is True


@pytest.mark.asyncio
async def test_elevenlabs_g3_m1_concurrent_cancel_and_post_cancel_handshake_close() -> None:
    # Case 1: start_task cancelled concurrently with session.cancel() while handshake returns WS
    gate1 = asyncio.Event()
    ws1 = _FakeWS([])

    async def _return_on_cancel(_url: str, **_kwargs: Any) -> _FakeWS:
        try:
            await gate1.wait()
        except asyncio.CancelledError:
            return ws1
        return ws1

    p1 = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.5,
        ws_connect_factory=_return_on_cancel,
    )
    s1 = p1.create_session(_cfg())
    t1 = asyncio.create_task(s1.start())
    await asyncio.sleep(0.02)
    t1.cancel()
    await asyncio.gather(s1.cancel("user_stop"), s1.cancel("dup"))
    with pytest.raises(asyncio.CancelledError):
        await t1
    await p1.close()
    assert ws1.closed is True
    assert s1._ws is None
    assert len(p1._cleanup_tasks) == 0

    # Case 2: handshake completes cleanly AFTER session.cancel() already ran
    gate2 = asyncio.Event()
    ws2 = _FakeWS([])

    async def _delayed_ws(_url: str, **_kwargs: Any) -> _FakeWS:
        await gate2.wait()
        return ws2

    p2 = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.5,
        ws_connect_factory=_delayed_ws,
    )
    s2 = p2.create_session(_cfg())
    t2 = asyncio.create_task(s2.start())
    await asyncio.sleep(0.02)
    await s2.cancel("early_cancel")
    gate2.set()
    await t2
    await p2.close()
    assert ws2.closed is True
    assert s2._ws is None
    assert len(p2._cleanup_tasks) == 0


@pytest.mark.asyncio
async def test_elevenlabs_m2_unexpected_connection_closed_emits_error_not_completed() -> None:
    from websockets.exceptions import ConnectionClosedError

    pcm1 = b"\x01\x02" * 120

    class _DroppingWS(_FakeWS):
        async def recv(self) -> Any:
            if not self._incoming.empty():
                return self._incoming.get_nowait()
            raise ConnectionClosedError(None, None)

    ws = _DroppingWS([json.dumps({"audio": base64.b64encode(pcm1).decode("ascii")})])

    async def _connect(_url: str, **_kwargs: Any) -> _DroppingWS:
        return ws

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        ws_connect_factory=_connect,
    )
    session = provider.create_session(_cfg())
    await session.start()
    events = await _collect_events(session)
    await session.close()
    await provider.close()

    assert any(isinstance(e, TTSAudioChunkEvent) for e in events)
    assert not any(isinstance(e, TTSSessionEndEvent) for e in events)
    assert isinstance(events[-1], TTSErrorEvent)
    assert events[-1].code == "tts_upstream_error"
    assert events[-1].retryable is True


@pytest.mark.asyncio
async def test_elevenlabs_g4_m1_timeout_then_external_cancel_closes_late_ws() -> None:
    release = asyncio.Event()
    late_ws = _FakeWS([])

    async def _stubborn_connect(_url: str, **_kwargs: Any) -> _FakeWS:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue
        return late_ws

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-secret-key-test",
        connect_timeout_seconds=0.05,
        ws_connect_factory=_stubborn_connect,
    )
    session = provider.create_session(_cfg())
    start_task = asyncio.create_task(session.start())
    # Wait past connect_timeout_seconds (0.05s) so start() is in timeout cleanup wait
    await asyncio.sleep(0.09)
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    assert len(provider._cleanup_tasks) >= 1
    release.set()
    await provider.close()
    assert late_ws.closed is True
    assert session._ws is None
    assert len(provider._cleanup_tasks) == 0


@pytest.mark.asyncio
async def test_elevenlabs_provider_close_hard_bounded_on_stubborn_task() -> None:
    import time

    entered = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn() -> None:
        entered.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    provider = ElevenLabsStreamingTTSProvider(api_key="el-secret-key-test")
    task = asyncio.create_task(_stubborn(), name="stubborn-provider-cleanup")
    provider._cleanup_tasks.add(task)
    task.add_done_callback(provider._cleanup_tasks.discard)
    await entered.wait()

    t0 = time.perf_counter()
    await asyncio.wait_for(provider.close(), timeout=2.8)
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.6
    assert len(provider._cleanup_tasks) == 1

    release.set()
    await asyncio.wait_for(task, timeout=1.0)
    await asyncio.sleep(0)
    assert len(provider._cleanup_tasks) == 0
