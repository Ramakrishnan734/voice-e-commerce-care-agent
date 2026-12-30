import { describe, expect, it, vi } from "vitest";
import { PCMCaptureEngine } from "../audio/pcmCaptureProcessor.js";
import { PCMPlaybackEngine } from "../audio/pcmPlaybackProcessor.js";
import { StreamingAudioPlayer } from "../audio/streamingAudioPlayer.js";
import { isStreamingVoiceEnabled } from "../streaming/featureFlag.js";
import {
  CODEC_MP3,
  CODEC_PCM_S16LE_24K,
  FLAG_EOS,
  FLAG_FIRST_AUDIO_CHUNK,
  FRAME_DOWNLINK,
  buildJsonEnvelope,
  packBinaryFrame,
} from "../streaming/protocol.js";
import { StreamingSessionController } from "../streaming/streamingSessionController.js";
import { WsVoiceClient } from "../streaming/wsVoiceClient.js";
import {
  CLOCK_DOMAINS,
  MAX_EVENTS_PER_TURN,
  MAX_NORMAL_EVENTS_PER_TURN,
  MAX_TURNS_RETAINED,
  MAX_WARNINGS_PER_TURN,
  MEASUREMENT_STATUS,
  UINT32_MOD,
  computeClockSafeDuration,
  createLatencyEvent,
  estimateBackendToFrontendMs,
  flattenServerWaterfallPayload,
  sanitizeLatencyMetadata,
  signedMod32Delta,
} from "./latencySchema.js";
import { LatencyTracker } from "./latencyTracker.js";
import {
  buildSessionSummary,
  buildTurnWaterfall,
  computeSameDomainOverlaps,
  formatWaterfallText,
  selectBottleneck,
} from "./latencyWaterfall.js";

function createFakeTimers(initialNow = 100) {
  let now = initialNow;
  let wallNow = 1700000000000;
  let nextId = 1;
  const timeouts = new Map();
  const intervals = new Map();
  return {
    nowFn: () => now,
    wallNowFn: () => wallNow,
    setWallNow(ms) {
      wallNow = ms;
    },
    setTimeoutFn: (fn, ms) => {
      const id = nextId++;
      timeouts.set(id, { fn, at: now + ms });
      return id;
    },
    clearTimeoutFn: (id) => timeouts.delete(id),
    setIntervalFn: (fn, ms) => {
      const id = nextId++;
      intervals.set(id, { fn, ms, nextAt: now + ms });
      return id;
    },
    clearIntervalFn: (id) => intervals.delete(id),
    advance(ms) {
      const target = now + ms;
      while (true) {
        let nextTime = Infinity;
        let kind = null;
        let key = null;
        for (const [id, t] of timeouts.entries()) {
          if (t.at <= target && t.at < nextTime) {
            nextTime = t.at;
            kind = "timeout";
            key = id;
          }
        }
        for (const [id, iv] of intervals.entries()) {
          if (iv.nextAt <= target && iv.nextAt < nextTime) {
            nextTime = iv.nextAt;
            kind = "interval";
            key = id;
          }
        }
        if (!kind) break;
        now = nextTime;
        if (kind === "timeout") {
          const t = timeouts.get(key);
          timeouts.delete(key);
          t?.fn();
        } else {
          const iv = intervals.get(key);
          if (iv) {
            iv.nextAt = now + iv.ms;
            iv.fn();
          }
        }
      }
      now = target;
    },
  };
}

function makeControllerHarness(options = {}) {
  const timers = createFakeTimers(options.initialNow ?? 100);
  const sockets = [];
  const bufferSources = [];
  const playbackEngines = [];
  const captureEngines = [];
  const mainToWorklet = [];
  const workletToMain = [];
  let failNextBufferStart = false;
  let decodeShouldFail = false;

  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      this.binaryType = "";
      this.sent = [];
      this.onopen = null;
      this.onmessage = null;
      this.onerror = null;
      this.onclose = null;
      sockets.push(this);
    }
    send(data) {
      this.sent.push(data);
    }
    close(code = 1000, reason = "") {
      this.readyState = 3;
      this.onclose?.({ code, reason });
    }
    serverOpen() {
      this.readyState = 1;
      this.onopen?.();
    }
    serverJson(type, payload = {}, extra = {}) {
      const raw = buildJsonEnvelope({
        eventType: type,
        sessionId: extra.sessionId ?? "sess-m27",
        seq: extra.seq ?? 1,
        tsMs: extra.tsMs ?? 10,
        generationId: extra.generationId ?? 0,
        turnId: extra.turnId ?? null,
        responseId: extra.responseId ?? null,
        payload,
      });
      this.onmessage?.({ data: raw });
    }
    serverBinary(genId, seq, byteLen = 640, { flags = 0, codec = CODEC_PCM_S16LE_24K, tsMs = 100 } = {}) {
      const payload = new Uint8Array(byteLen);
      const packed = packBinaryFrame({
        frameType: FRAME_DOWNLINK,
        codec,
        flags,
        generationId: genId,
        seq,
        tsMs,
        payload,
      });
      const buf = packed.buffer.slice(packed.byteOffset, packed.byteOffset + packed.byteLength);
      this.onmessage?.({ data: buf });
    }
  }

  class FakeAudioWorkletNode {
    constructor(ctx, name, opts) {
      this.ctx = ctx;
      this.name = name;
      this.opts = opts;
      this.connected = false;
      this.portClosed = false;
      this.port = {
        onmessage: null,
        close: () => {
          this.portClosed = true;
        },
        postMessage: (msg) => {
          if (!this.engine) return;
          mainToWorklet.push({ node: this, msg });
        },
      };
      const deliverFromWorklet = (msg) => {
        workletToMain.push({ node: this, msg });
      };
      if (name === "pcm-playback-processor") {
        this.engine = new PCMPlaybackEngine({
          sampleRate: ctx.sampleRate,
          postMessage: deliverFromWorklet,
        });
        playbackEngines.push({ node: this, engine: this.engine });
      } else {
        this.engine = new PCMCaptureEngine({
          inputSampleRate: ctx.sampleRate,
          connectionEpoch: opts?.processorOptions?.connectionEpoch ?? 0,
          postMessage: deliverFromWorklet,
        });
        captureEngines.push({ node: this, engine: this.engine });
      }
    }
    connect() {
      this.connected = true;
    }
    disconnect() {
      this.connected = false;
    }
  }

  class FakeAudioContext {
    constructor() {
      this.sampleRate = 48000;
      this.state = "running";
      this.currentTime = 0;
      this.baseLatency = 0.01;
      this.outputLatency = 0.02;
      this.destination = { id: "dest" };
      this.audioWorklet = {
        addModule: vi.fn(async () => {}),
      };
    }
    resume() {
      this.state = "running";
      return Promise.resolve();
    }
    close() {
      this.state = "closed";
      return Promise.resolve();
    }
    createGain() {
      return {
        gain: { value: 1 },
        connect() {},
        disconnect() {},
      };
    }
    createAnalyser() {
      return {
        fftSize: 64,
        frequencyBinCount: 32,
        connect() {},
        disconnect() {},
        getByteFrequencyData(arr) {
          arr.fill(100);
        },
      };
    }
    createMediaStreamSource() {
      return { connect() {}, disconnect() {} };
    }
    createBufferSource() {
      const src = {
        buffer: null,
        onended: null,
        started: false,
        stopped: false,
        connect() {},
        disconnect() {},
        start() {
          if (failNextBufferStart) {
            failNextBufferStart = false;
            throw new Error("start_boom");
          }
          src.started = true;
        },
        stop() {
          src.stopped = true;
        },
      };
      bufferSources.push(src);
      return src;
    }
    async decodeAudioData() {
      if (decodeShouldFail) {
        decodeShouldFail = false;
        throw new Error("bad_mp3");
      }
      return { duration: 1.25, sampleRate: 48000, length: 60000 };
    }
  }

  const fakeMediaDevices = {
    getUserMedia: vi.fn(async () => ({
      getTracks: () => [{ stop: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }],
      getAudioTracks: () => [{ stop: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }],
    })),
  };

  let controller;
  const api = {
    checkHealth: vi.fn(async () => ({ ok: true })),
    startSession: vi.fn(async () => ({ session_id: "sess-m27" })),
    verifyOtp: vi.fn(async () => ({
      status: "success",
      response_text: "OTP verified",
      audio_base64: options.otpAudioBase64 ?? "AAAA",
      tts_fallback: false,
      session_ended: false,
      latency_ms: { total_ms: 88 },
    })),
    resendOtp: vi.fn(async () => ({
      status: "otp_required",
      response_text: "Resent",
      audio_base64: null,
      tts_fallback: true,
      session_ended: false,
    })),
    endSession: vi.fn(async () => ({})),
    ...options.api,
  };

  const player = new StreamingAudioPlayer({
    AudioContextCtor: FakeAudioContext,
    AudioWorkletNodeCtor: options.disableWorklet ? undefined : FakeAudioWorkletNode,
    mediaDevices: fakeMediaDevices,
    setTimeoutFn: timers.setTimeoutFn,
    clearTimeoutFn: timers.clearTimeoutFn,
    onFirstAudioPlayed: (msg) => controller._handleFirstAudioPlayed(msg),
    onPlaybackFlushed: (msg) => controller._handlePlaybackFlushed(msg),
    onPlaybackDrained: (msg) => controller._handlePlaybackDrained(msg),
    onEosNoop: (msg) => controller._handleEosNoop(msg),
    onAudioStateChange: (s) => controller._handleAudioStateChange(s),
    onCaptureFrame: (buf) => controller._handleCaptureFrame(buf),
    onCaptureEnded: () => controller._handleCaptureEnded(),
    onAudioError: (err) => controller._handleAudioError(err),
    onTruncation: (info) => controller._handleTruncation(info),
    onMp3Finished: (info) => controller._handleMp3Finished(info),
  });

  const wsClient = new WsVoiceClient({
    WebSocketCtor: FakeWebSocket,
    nowFn: timers.nowFn,
    setTimeoutFn: timers.setTimeoutFn,
    clearTimeoutFn: timers.clearTimeoutFn,
    setIntervalFn: timers.setIntervalFn,
    clearIntervalFn: timers.clearIntervalFn,
    apiBase: "http://localhost:8000",
    origin: "http://localhost:5173",
    onEpochChange: (epoch, meta) => controller._handleEpochChange(epoch, meta),
    onSocketOpen: ({ epoch }) =>
      controller.latencyTracker.recordSessionEvent("ws.open", {
        connectionEpoch: epoch,
        component: "frontend_ws",
        stage: "ws_connect",
        source: "local_hook",
      }),
    onSessionStartSent: ({ epoch }) =>
      controller.latencyTracker.recordSessionEvent("ws.session_start_sent", {
        connectionEpoch: epoch,
        component: "frontend_ws",
        stage: "ws_connect",
        source: "local_hook",
      }),
    onHeartbeatPong: (cal) => controller.latencyTracker.recordHeartbeatPong(cal),
    onTransientClose: ({ epoch, code }) => {
      controller.latencyTracker.clearCalibration();
      controller.latencyTracker.recordSessionEvent("ws.close", {
        connectionEpoch: epoch,
        component: "frontend_ws",
        stage: "ws_connect",
        source: "local_hook",
        metadata: { close_code: code, is_reconnect: true },
      });
    },
    onReconnectScheduled: ({ epoch, attempt, delayMs, code }) =>
      controller.latencyTracker.recordSessionEvent("ws.reconnect_scheduled", {
        connectionEpoch: epoch,
        component: "frontend_ws",
        stage: "ws_connect",
        source: "local_hook",
        metadata: { attempt, delay_ms: delayMs, close_code: code, is_reconnect: true },
      }),
    onSessionReady: (env, epoch) => controller._handleSessionReady(env, epoch),
    onControlEvent: (env, epoch) => controller._handleControlEvent(env, epoch),
    onBinaryFrame: (frame, epoch) => controller._handleBinaryFrame(frame, epoch),
    onStateChange: (wsState) => controller._patchState({ wsState }),
    onClose: (info) => controller._handleWsClose(info),
    onProtocolError: (err) => controller._handleProtocolError(err),
  });

  controller = new StreamingSessionController({
    api,
    player,
    wsClient,
    nowFn: timers.nowFn,
    wallNowFn: timers.wallNowFn,
    setTimeoutFn: timers.setTimeoutFn,
    clearTimeoutFn: timers.clearTimeoutFn,
    rafFn: (cb) => timers.setTimeoutFn(cb, 0),
    cancelRafFn: timers.clearTimeoutFn,
  });

  const flushPorts = () => {
    let guard = 0;
    while ((mainToWorklet.length > 0 || workletToMain.length > 0) && guard < 100) {
      guard += 1;
      while (mainToWorklet.length > 0) {
        const item = mainToWorklet.shift();
        if (!item.node.portClosed) {
          item.node.engine?.handleMessage(item.msg);
        }
      }
      while (workletToMain.length > 0) {
        const item = workletToMain.shift();
        if (!item.node.portClosed) {
          item.node.port.onmessage?.({ data: item.msg });
        }
      }
    }
  };

  const pumpPlaybackQuanta = (count = 2) => {
    flushPorts();
    const entry = playbackEngines[playbackEngines.length - 1];
    if (!entry) return;
    const out = [new Float32Array(128)];
    for (let i = 0; i < count; i += 1) {
      entry.engine.process([out]);
      flushPorts();
    }
  };

  return {
    controller,
    api,
    player,
    wsClient,
    timers,
    sockets,
    bufferSources,
    playbackEngines,
    captureEngines,
    flushWorkletOut: flushPorts,
    pumpPlaybackQuanta,
    setFailNextBufferStart: (v) => {
      failNextBufferStart = v;
    },
    setDecodeShouldFail: (v) => {
      decodeShouldFail = v;
    },
    getLastSocket: () => sockets[sockets.length - 1],
  };
}

async function flushMicrotasks(n = 8) {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
}

async function bootSession(h, capabilities = {}) {
  const startPromise = h.controller.startCall();
  h.timers.advance(25);
  await startPromise;
  await flushMicrotasks();
  const ws = h.getLastSocket();
  h.timers.advance(20);
  ws.serverOpen();
  h.timers.advance(15);
  ws.serverJson(
    "session.ready",
    {
      active_generation_id: 0,
      tts_streaming: true,
      vad_enabled: true,
      barge_in_enabled: true,
      ...capabilities,
    },
    { tsMs: 50 }
  );
  await flushMicrotasks();
  return ws;
}

describe("M27 Latency Schema & Privacy Allowlist", () => {
  it("enforces closed enums, token regexes, UUID v4 discarded_turn_id, and drops PII/secrets/free-text", () => {
    const uuid = "123e4567-e89b-42d3-a456-426614174000";
    const sanitized = sanitizeLatencyMetadata({
      provider: "SARVAM",
      llm_provider: "evil-unknown-provider",
      mode: "llm_stream",
      reason: "not_in_enum_free_text_secret_123456",
      cancel_reason: "barge_in",
      error_code: "rate_limit_exceeded",
      failure_reason: "contains spaces and secret!",
      discarded_turn_id: uuid,
      text: "My OTP is 482913 and phone +919876543210",
      delta: "secret token",
      full_text: "full transcript",
      audio_base64: "QUJDRA==",
      message: "provider error containing sk-123456",
      structured_data: { otp: "999999" },
      authorization: "Bearer sk-secret",
      ttft_ms: 142.345,
      stt_ms: NaN,
      latency_ms: Infinity,
      grounded: true,
      is_valid: "true",
      token_index: 0,
    });

    expect(sanitized).toEqual({
      provider: "sarvam",
      mode: "llm_stream",
      reason: "unknown",
      cancel_reason: "barge_in",
      error_code: "rate_limit_exceeded",
      discarded_turn_id: uuid,
      ttft_ms: 142.35,
      grounded: true,
      token_index: 0,
    });
    expect(JSON.stringify(sanitized)).not.toMatch(/482913|9876543210|sk-123456|QUJDRA|secret/);
  });

  it("flattens nested metrics.turn_waterfall payloads defensively and strips unknown nested keys", () => {
    const flat = flattenServerWaterfallPayload({
      mode: "llm_stream",
      barge_in_ms: 42.678,
      providers: { stt: "sarvam", llm: "groq", tts: "elevenlabs", secret: "nope" },
      stages_ms: {
        vad_endpoint_ms: 120,
        stt_final_ms: 210,
        llm_route_ms: 35,
        db_agent_ms: 60,
        llm_ttft_ms: 95,
        sentence_buffer_ms: 18,
        tts_ttfb_ms: 150,
        e2e_server_ttfa_ms: 520,
        injected_key: "drop_me",
      },
      transcript: "never allow",
    });

    expect(flat).toEqual({
      mode: "llm_stream",
      barge_in_ms: 42.68,
      stt_provider: "sarvam",
      llm_provider: "groq",
      tts_provider: "elevenlabs",
      vad_endpoint_ms: 120,
      stt_final_ms: 210,
      llm_route_ms: 35,
      db_agent_ms: 60,
      llm_ttft_ms: 95,
      sentence_buffer_ms: 18,
      tts_ttfb_ms: 150,
      e2e_server_ttfa_ms: 520,
    });
  });

  it("keeps VITE_STREAMING_VOICE_ENABLED defaulting to false", () => {
    expect(isStreamingVoiceEnabled({ VITE_STREAMING_VOICE_ENABLED: undefined })).toBe(false);
    expect(isStreamingVoiceEnabled({ VITE_STREAMING_VOICE_ENABLED: "false" })).toBe(false);
  });
});

describe("M27 Clock Correctness & Calibration Safety", () => {
  it("rejects cross-domain and cross-epoch subtractions and preserves negative durations as invalid", () => {
    const feEv = {
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      connectionEpoch: 1,
      monotonicMs: 100,
      backendMonotonicMs: 10,
    };
    const beEv = {
      clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      connectionEpoch: 1,
      monotonicMs: 150,
      backendMonotonicMs: 50,
    };
    const beEpoch2 = {
      clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      connectionEpoch: 2,
      monotonicMs: 200,
      backendMonotonicMs: 70,
    };

    expect(
      computeClockSafeDuration(feEv, beEv, CLOCK_DOMAINS.FRONTEND_MONOTONIC)
    ).toMatchObject({ durationMs: null, status: MEASUREMENT_STATUS.INVALID, warning: "invalid_clock_domain" });

    expect(
      computeClockSafeDuration(beEv, beEpoch2, CLOCK_DOMAINS.BACKEND_MONOTONIC)
    ).toMatchObject({
      durationMs: null,
      status: MEASUREMENT_STATUS.INVALID,
      warning: "cross_epoch_backend_clock",
    });

    const later = { ...feEv, monotonicMs: 80 };
    expect(
      computeClockSafeDuration(feEv, later, CLOCK_DOMAINS.FRONTEND_MONOTONIC)
    ).toMatchObject({ durationMs: null, status: MEASUREMENT_STATUS.INVALID, warning: "negative_duration" });
  });

  it("handles uint32 wraparound, odd-RTT 0.5 ms phase skew, and +/-1h Date.now() jumps", () => {
    expect(signedMod32Delta(0x00000100 - 0xffffff00)).toBe(0x200);
    expect(signedMod32Delta(0xffffff00 - 0x00000100)).toBe(-0x200);
    expect(signedMod32Delta(0.5)).toBe(0.5);
    expect(signedMod32Delta(-0.5)).toBe(-0.5);

    const start = {
      clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      connectionEpoch: 1,
      backendMonotonicMs: 0xffffff00,
    };
    const end = {
      clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      connectionEpoch: 1,
      backendMonotonicMs: 0x00000100,
    };
    expect(computeClockSafeDuration(start, end, CLOCK_DOMAINS.BACKEND_MONOTONIC)).toEqual({
      durationMs: 512,
      status: MEASUREMENT_STATUS.MEASURED,
      warning: null,
      wrapped: true,
    });

    // Odd RTT (15 ms -> 7.5 ms half-RTT) across uint32 boundary
    const cal = {
      epoch: 1,
      rttMs: 15,
      serverOffsetMs: signedMod32Delta(500 - (0xfffffffa + 7.5)),
      anchorFeMs: 1000.5,
      anchorServerTsMs: 0xffffff80,
    };
    const est = estimateBackendToFrontendMs(0x00000080, 1, cal);
    expect(est).toEqual({
      feMs: 1256.5,
      status: MEASUREMENT_STATUS.ESTIMATED,
      reason: null,
      uncertaintyMs: 7.5,
    });

    // Immune to +/-1h wall clock jumps
    const timers = createFakeTimers(500);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);
    tracker.recordCaptureEvent("capture.start_requested");
    timers.setWallNow(1700000000000 + 3600000);
    timers.advance(40);
    tracker.recordCaptureEvent("capture.input_end_sent");
    timers.setWallNow(1700000000000 - 3600000);
    timers.advance(120);
    tracker.recordSttEvent("final", { turn_id: "srv-1", ts_ms: 150, payload: { stt_ms: 20 } }, 1);
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "srv-1", generation_id: 2, ts_ms: 200, payload: {} }, 1);
    tracker.recordPlaybackEvent("playback.first_audio_played", 2, 1);
    const wf = tracker.getSnapshot().latestTurn;
    expect(wf.milestones.clientPerceivedTtfaMs.valueMs).toBe(120);
  });

  it("handles ws.onopen connectPerfMs shift, invalid pong reset, outlier pong preserving tracker calibration, and reconnect clear", () => {
    const timers = createFakeTimers(100);
    const pongs = [];
    const sockets = [];
    class FakeWs {
      constructor() {
        this.readyState = 0;
        this.sent = [];
        sockets.push(this);
      }
      send(d) {
        this.sent.push(d);
      }
      close(code = 1000, reason = "") {
        this.readyState = 3;
        this.onclose?.({ code, reason });
      }
    }
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    const client = new WsVoiceClient({
      WebSocketCtor: FakeWs,
      nowFn: timers.nowFn,
      setTimeoutFn: timers.setTimeoutFn,
      clearTimeoutFn: timers.clearTimeoutFn,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      apiBase: "http://localhost:8000",
      origin: "http://localhost:5173",
      onEpochChange: (epoch, meta) => tracker.onEpochChange(epoch, meta),
      onHeartbeatPong: (cal) => {
        pongs.push(cal);
        tracker.recordHeartbeatPong(cal);
      },
    });
    client.connect("sess-cal");
    const ws = sockets[0];
    // Simulate delayed ws.onopen shifting connectPerfMs forward by 300 ms
    timers.advance(300);
    ws.readyState = 1;
    ws.onopen();
    // Send valid pong at now=440 (connectPerfMs=400, sentTs=10, received rel=40 -> rawRtt=30)
    timers.advance(40);
    ws.onmessage({
      data: buildJsonEnvelope({
        eventType: "pong",
        sessionId: "sess-cal",
        seq: 1,
        tsMs: 900,
        payload: { client_ts_ms: 10, server_ts_ms: 900 },
      }),
    });
    expect(pongs).toHaveLength(1);
    expect(client.rttMs).toBe(30);
    expect(client.anchorFeMs).toBe(425);
    expect(tracker.calibration.anchorFeMs).toBe(425);

    // Outlier pong (> 60000 ms RTT): clears ALL 5 fields on WsVoiceClient without emitting onHeartbeatPong
    ws.onmessage({
      data: buildJsonEnvelope({
        eventType: "pong",
        sessionId: "sess-cal",
        seq: 2,
        tsMs: 950,
        payload: { client_ts_ms: UINT32_MOD - 70000, server_ts_ms: 950 },
      }),
    });
    expect(pongs).toHaveLength(1);
    expect(client.rttMs).toBeNull();
    expect(client.serverOffsetMs).toBeNull();
    expect(client.lastPongAtMs).toBeNull();
    expect(client.anchorFeMs).toBeNull();
    expect(client.anchorServerTsMs).toBeNull();
    // Prior valid same-epoch calibration inside LatencyTracker remains intact until epoch change
    expect(tracker.calibration.anchorFeMs).toBe(425);

    // Invalid pong clears all 5 fields
    ws.onmessage({
      data: buildJsonEnvelope({
        eventType: "pong",
        sessionId: "sess-cal",
        seq: 3,
        tsMs: 960,
        payload: { client_ts_ms: 10, server_ts_ms: -5 },
      }),
    });
    expect(client.anchorFeMs).toBeNull();

    // Reconnect clears calibration in both client and tracker
    ws.close(1006, "drop");
    timers.advance(500);
    expect(client.connectionEpoch).toBe(2);
    expect(tracker.calibration.anchorFeMs).toBeNull();
    expect(client.anchorFeMs).toBeNull();
  });

  it("rejects negative server-reported scalars as INVALID with negative_duration warning", () => {
    const timers = createFakeTimers(0);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);
    tracker.recordSttEvent("partial", { turn_id: "t1", ts_ms: 100, payload: { latency_ms: -5 } }, 1);
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t1", generation_id: 2, ts_ms: 150, payload: {} }, 1);
    tracker.recordResponseEvent("llm.response_end", { turn_id: "t1", generation_id: 2, ts_ms: 200, payload: { ttft_ms: -12 } }, 1);
    tracker.recordServerWaterfall(
      {
        turn_id: "t1",
        generation_id: 2,
        ts_ms: 250,
        payload: { barge_in_ms: -3, stages_ms: { e2e_server_ttfa_ms: -100, llm_ttft_ms: -2 } },
      },
      1
    );
    const wf = tracker.getSnapshot().latestTurn;
    expect(wf.milestones.firstTranscriptMs).toMatchObject({ valueMs: null, measurementStatus: MEASUREMENT_STATUS.INVALID });
    expect(wf.milestones.firstTokenMs).toMatchObject({ valueMs: null, measurementStatus: MEASUREMENT_STATUS.INVALID });
    expect(wf.milestones.serverE2eTtfaMs).toMatchObject({ valueMs: null, measurementStatus: MEASUREMENT_STATUS.INVALID });
    expect(wf.milestones.bargeInStopMs).toMatchObject({ valueMs: null, measurementStatus: MEASUREMENT_STATUS.INVALID });
    expect(wf.warnings).toContain("negative_duration");
  });
});

describe("M27 Async StreamingSessionController Integration & Correlation", () => {
  it("correlates a full streaming turn and populates getDiagnostics().latency from milestones/stages", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    await h.controller.toggleMic();
    h.timers.advance(50);
    h.controller._handleCaptureFrame(new ArrayBuffer(1024));
    h.timers.advance(30);
    ws.serverJson("vad.speech_start", { vad_onset_ms: 100, frame_seq: 1, probability: 0.9 }, { turnId: "t-srv-1", tsMs: 120 });
    h.timers.advance(100);
    ws.serverJson("transcript.partial", { text: "where is my order", provider: "sarvam", latency_ms: 140 }, { turnId: "t-srv-1", tsMs: 220 });
    h.timers.advance(80);
    ws.serverJson("vad.speech_end", { vad_endpoint_ms: 420, speech_duration_ms: 300, silence_duration_ms: 120 }, { turnId: "t-srv-1", tsMs: 300 });
    h.timers.advance(50);
    ws.serverJson("transcript.final", { text: "where is my order", provider: "sarvam", stt_ms: 90, is_valid: true }, { turnId: "t-srv-1", tsMs: 350 });
    h.timers.advance(40);
    ws.serverJson("turn.agent_result", { status: "success", response_mode_effective: "llm_stream" }, { turnId: "t-srv-1", generationId: 2, tsMs: 390 });
    h.timers.advance(10);
    ws.serverJson("llm.response_start", { mode: "llm_stream" }, { turnId: "t-srv-1", generationId: 2, tsMs: 400 });
    h.timers.advance(45);
    ws.serverJson("llm.token", { delta: "Your ", index: 0 }, { turnId: "t-srv-1", generationId: 2, tsMs: 445 });
    h.timers.advance(55);
    ws.serverJson("tts.audio_start", { provider: "elevenlabs", codec: "pcm_s16le_24k", sample_rate: 24000, source_mode: "clause_stream" }, { turnId: "t-srv-1", generationId: 2, tsMs: 500 });
    h.timers.advance(20);
    ws.serverBinary(2, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 520 });
    h.pumpPlaybackQuanta(2);
    h.timers.advance(40);
    ws.serverJson("llm.response_end", { ttft_ms: 45, total_ms: 170, grounded: true, finish_reason: "stop" }, { turnId: "t-srv-1", generationId: 2, tsMs: 560 });
    h.timers.advance(40);
    ws.serverJson("tts.audio_end", { provider: "elevenlabs", ttfb_ms: 35, total_ms: 210, chunks_sent: 1, finish_reason: "completed" }, { turnId: "t-srv-1", generationId: 2, tsMs: 600 });
    ws.serverBinary(2, 2, 0, { flags: FLAG_EOS, tsMs: 610 });
    h.pumpPlaybackQuanta(20);

    const diag = h.controller.getDiagnostics().latency;
    expect(diag.turnCount).toBe(1);
    expect(diag.latestOutcome).toBe("completed");
    expect(diag.latestTtfaMs).toBeTypeOf("number");
    expect(diag.latestSttFinalMs).toBe(90);
    expect(diag.latestLlmTtftMs).toBe(45);
    expect(diag.latestTtsTtfbMs).toBe(35);

    const wf = h.controller.getLatencyReport().latestTurn;
    // vad_onset_ms and vad_endpoint_ms are cumulative timestamps; only vad_utterance_span diff is derived
    expect(wf.stages.find((s) => s.id === "vad_utterance_span")?.durationMs).toBe(320);
    expect(wf.stages.find((s) => s.id === "vad_onset_ms")).toBeUndefined();
    expect(wf.stages.find((s) => s.id === "vad_endpoint_ms")).toBeUndefined();
  });

  it("isolates pre-handoff stt_gen=1 on barge-in and attributes vad_barge_in bargeInStopMs to Turn 2 in BOTH wire orderings", async () => {
    for (const order of ["vad_first", "interrupt_first"]) {
      const h = makeControllerHarness();
      const ws = await bootSession(h);
      // Calibrate epoch 1 with RTT=20 ms -> anchorServerTsMs=1000, anchorFeMs=160
      ws.serverJson("pong", { client_ts_ms: 10, server_ts_ms: 1000 }, { tsMs: 1000 });
      const calAnchorFe = h.controller.latencyTracker.calibration.anchorFeMs;
      expect(calAnchorFe).not.toBeNull();

      // Turn 1 starts at server tsMs=1000, plays gen=1
      ws.serverJson("vad.speech_start", { vad_onset_ms: 100 }, { turnId: "turn-1", tsMs: 1000 });
      ws.serverJson("vad.speech_end", { vad_endpoint_ms: 300, speech_duration_ms: 200, silence_duration_ms: 100 }, { turnId: "turn-1", tsMs: 1200 });
      ws.serverJson("turn.agent_result", { status: "success", response_mode_effective: "llm_stream" }, { turnId: "turn-1", generationId: 1, tsMs: 1250 });
      ws.serverBinary(1, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 1300 });
      h.pumpPlaybackQuanta(2);

      // Advance well past Turn 1's own vad.speech_start
      h.timers.advance(500);
      const t2VadTs = 1500;
      const sendT2Vad = () => {
        ws.serverJson("vad.speech_start", { vad_onset_ms: 600 }, { turnId: "turn-2", generationId: 1, tsMs: t2VadTs });
        // Pre-handoff transcript.partial carrying stale stt_gen=1 MUST NOT poison turnKeyByGeneration
        ws.serverJson("transcript.partial", { text: "wait", provider: "sarvam", latency_ms: 50 }, { turnId: "turn-2", generationId: 1, tsMs: t2VadTs + 10 });
      };
      const sendInterrupt = () => {
        ws.serverJson(
          "response.interrupted",
          {
            cancelled_generation_id: 1,
            active_generation_id: 2,
            trigger_source: "vad_barge_in",
            reason: "barge_in",
            cancel_propagation_ms: 12,
          },
          { generationId: 2, tsMs: t2VadTs + 15 }
        );
      };

      if (order === "vad_first") {
        sendT2Vad();
        sendInterrupt();
      } else {
        sendInterrupt();
        sendT2Vad();
      }
      h.timers.advance(25);
      h.pumpPlaybackQuanta(4);

      const report = h.controller.getLatencyReport();
      expect(report.turns).toHaveLength(2);
      const t1 = report.turns[0];
      const t2 = report.turns[1];
      expect(t1.turnId).toBe("turn-1");
      expect(t2.turnId).toBe("turn-2");
      expect(t1.outcome).toBe("interrupted");
      // Must measure against Turn 2's vad.speech_start (1500), NOT Turn 1's (1000)!
      const expectedFeOfT2Vad = calAnchorFe + (t2VadTs - 1000);
      const t1Stopped = report.rawTurnEvents[t1.turnKey].find((e) => e.eventName === "playback.stopped");
      expect(t1.milestones.bargeInStopMs.source).toBe("vad_barge_in");
      expect(t1.milestones.bargeInStopMs.valueMs).toBeCloseTo(t1Stopped.monotonicMs - expectedFeOfT2Vad, 1);
      expect(t1.milestones.bargeInStopMs.valueMs).toBeLessThan(100);
    }
  });

  it("marks interrupt_recv_to_flush unavailable with pre_flushed_by_client_stop on manual stopSpeaking()", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t1", generationId: 1, tsMs: 100 });
    ws.serverBinary(1, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 110 });
    h.pumpPlaybackQuanta(2);

    h.timers.advance(30);
    expect(h.controller.stopSpeaking()).toBe(true);
    h.timers.advance(5);
    h.pumpPlaybackQuanta(3);
    // Delayed server response.interrupted arrives AFTER local flush already emitted playback.stopped
    h.timers.advance(60);
    ws.serverJson(
      "response.interrupted",
      { cancelled_generation_id: 1, active_generation_id: 2, trigger_source: "client_cancel", reason: "user_stop" },
      { generationId: 2, tsMs: 200 }
    );

    const wf = h.controller.getLatencyReport().latestTurn;
    expect(wf.stages.find((s) => s.id === "client_stop_to_flush")?.measurementStatus).toBe("measured");
    expect(wf.stages.find((s) => s.id === "interrupt_recv_to_flush")).toMatchObject({
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
      durationMs: null,
      note: "pre_flushed_by_client_stop",
    });
    expect(wf.warnings).not.toContain("negative_duration");
  });

  it("keeps VAD-disabled push-to-talk unified via pendingInputEndTurnKey without missing_speech_start", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h, { vad_enabled: false });

    await h.controller.toggleMic();
    h.controller._handleCaptureFrame(new ArrayBuffer(640));
    h.timers.advance(200);
    const stopMicPromise = h.controller.toggleMic();
    h.timers.advance(10);
    h.flushWorkletOut();
    await stopMicPromise;
    await flushMicrotasks();

    h.timers.advance(90);
    ws.serverJson("transcript.final", { text: "cancel my order", provider: "groq_whisper", stt_ms: 85, is_valid: true }, { turnId: "ptt-1", tsMs: 350 });

    const turns = h.controller.getLatencyReport().turns;
    expect(turns).toHaveLength(1);
    expect(turns[0].turnId).toBe("ptt-1");
    expect(turns[0].warnings).not.toContain("missing_speech_start");
    expect(turns[0].warnings).toContain("vad_disabled_passthrough");
  });

  it("handles reconnect turn-001 reset and scopes buildSessionSummary to the active epoch", async () => {
    const h = makeControllerHarness();
    const ws1 = await bootSession(h);

    ws1.serverJson("vad.speech_start", { vad_onset_ms: 10 }, { turnId: "turn-001", tsMs: 100 });
    ws1.serverJson("turn.agent_result", { status: "success" }, { turnId: "turn-001", generationId: 1, tsMs: 150 });
    ws1.serverBinary(1, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 160 });
    h.pumpPlaybackQuanta(2);
    ws1.serverBinary(1, 2, 0, { flags: FLAG_EOS, tsMs: 170 });
    h.pumpPlaybackQuanta(20);

    ws1.close(1006, "network");
    h.timers.advance(500);
    const ws2 = h.getLastSocket();
    expect(ws2).not.toBe(ws1);
    h.timers.advance(30);
    ws2.serverOpen();
    h.timers.advance(25);
    ws2.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true, vad_enabled: true }, { tsMs: 10 });
    ws2.serverJson("vad.speech_start", { vad_onset_ms: 10 }, { turnId: "turn-001", tsMs: 50 });

    const report = h.controller.getLatencyReport();
    expect(report.turns).toHaveLength(2);
    expect(report.turns[0].connectionEpoch).toBe(1);
    expect(report.turns[1].connectionEpoch).toBe(2);
    expect(report.sessionSummary.wsHandshakeMs).toBe(30);
    expect(report.sessionSummary.wsReadinessMs).toBe(25);

    // Direct buildSessionSummary check with explicit activeEpoch
    const ep1Summary = buildSessionSummary(report.sessionEvents, null, 1);
    expect(ep1Summary.wsHandshakeMs).toBe(20);
    expect(ep1Summary.wsReadinessMs).toBe(15);
  });

  it("handles turn.superseded(discarded_turn_id), idle otp_submitted preserving completed turn, Case B completed_truncated, and fallback_text_only", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    // Completed turn 1 + idle otp_submitted force_fence
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-done", generationId: 1, tsMs: 100 });
    ws.serverBinary(1, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 110 });
    h.pumpPlaybackQuanta(2);
    ws.serverBinary(1, 2, 0, { flags: FLAG_EOS, tsMs: 120 });
    h.pumpPlaybackQuanta(20);
    expect(h.controller.getLatencyReport().turns[0].outcome).toBe("completed");
    ws.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2, trigger_source: "otp_submitted", reason: "otp_submitted" }, { generationId: 2, tsMs: 130 });
    expect(h.controller.getLatencyReport().turns[0].outcome).toBe("completed");

    // turn.superseded matched strictly by discarded_turn_id
    ws.serverJson("vad.speech_start", { vad_onset_ms: 50 }, { turnId: "t-old", tsMs: 140 });
    ws.serverJson("turn.superseded", { discarded_turn_id: "t-old", reason: "new_turn" }, { generationId: 99, tsMs: 150 });
    expect(h.controller.getLatencyReport().turns[1].outcome).toBe("superseded");

    // Case B: tts_fallback=true && truncated && chunks_sent>0 -> stays completed_truncated after playback.ended
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-caseb", generationId: 3, tsMs: 200 });
    ws.serverBinary(3, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 210 });
    h.pumpPlaybackQuanta(2);
    ws.serverJson("tts.audio_end", { provider: "elevenlabs", tts_fallback: true, chunks_sent: 1, finish_reason: "truncated" }, { turnId: "t-caseb", generationId: 3, tsMs: 220 });
    ws.serverBinary(3, 2, 0, { flags: FLAG_EOS, tsMs: 225 });
    h.pumpPlaybackQuanta(20);
    expect(h.controller.getLatencyReport().turns[2].outcome).toBe("completed_truncated");

    // fallback_text_only
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-fb", generationId: 4, tsMs: 300 });
    ws.serverJson("tts.audio_end", { provider: "elevenlabs", tts_fallback: true, chunks_sent: 0, finish_reason: "fallback" }, { turnId: "t-fb", generationId: 4, tsMs: 310 });
    expect(h.controller.getLatencyReport().turns[3].outcome).toBe("fallback_text_only");
    expect(h.controller.getLatencyReport().turns[3].milestones.clientPerceivedTtfaMs.note).toBe("text_only_fallback");
  });

  it("records synchronous mp3_buffer_stopped_sync when !playbackNode stops an active WS MP3 buffer", async () => {
    const h = makeControllerHarness({ disableWorklet: true });
    const ws = await bootSession(h);

    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-mp3", generationId: 5, tsMs: 100 });
    ws.serverBinary(5, 1, 128, { flags: FLAG_FIRST_AUDIO_CHUNK | FLAG_EOS, codec: CODEC_MP3, tsMs: 110 });
    await flushMicrotasks(12);
    expect(h.player.playbackNode).toBeNull();
    expect(h.player.activeBufferSourceGen).toBe(5);

    ws.serverJson("response.interrupted", { cancelled_generation_id: 5, active_generation_id: 6, trigger_source: "vad_barge_in", reason: "barge_in" }, { generationId: 6, tsMs: 140 });
    const events = h.controller.getLatencyReport().rawTurnEvents["t-001"];
    const stopEv = events.find((e) => e.eventName === "playback.stopped");
    expect(stopEv).toBeDefined();
    expect(stopEv.metadata.note).toBe("mp3_buffer_stopped_sync");
    expect(stopEv.metadata.ramp_completed).toBe(false);
  });

  it("handles REST OTP lifecycle: back-to-back start_failed orphan closure, no-audio fallback, WS preemption, and Stop before goodbye drain", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    // 1. OTP #1 starts playing; OTP #2 stops OTP #1 internally then start() throws
    await h.controller.verifyOtp("123456");
    await flushMicrotasks();
    expect(h.controller.latencyTracker.playingOtpTurnKey).toBe("t-001");

    h.setFailNextBufferStart(true);
    await h.controller.verifyOtp("654321");
    await flushMicrotasks();
    let turns = h.controller.getLatencyReport().turns;
    expect(turns[0].outcome).toBe("interrupted");
    expect(turns[1].outcome).toBe("failed");
    expect(h.controller.latencyTracker.inFlightOtpTurnKey).toBeNull();
    expect(h.controller.latencyTracker.playingOtpTurnKey).toBeNull();

    // 2. No-audio fallback else branch
    await h.controller.resendOtp();
    await flushMicrotasks();
    turns = h.controller.getLatencyReport().turns;
    expect(turns[2].outcome).toBe("fallback_text_only");

    // 3. WS preemption while REST OTP is playing
    await h.controller.verifyOtp("111111");
    await flushMicrotasks();
    expect(h.controller.latencyTracker.playingOtpTurnKey).toBe("t-004");
    ws.serverBinary(2, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 500 });
    turns = h.controller.getLatencyReport().turns;
    expect(turns[3].outcome).toBe("interrupted");
    const otpStoppedEv = h.controller.getLatencyReport().rawTurnEvents["t-004"].find((e) => e.eventName === "otp.audio_stopped");
    expect(otpStoppedEv?.metadata?.reason).toBe("preempted_by_ws");

    // 4. Stop button emits otp.audio_stopped BEFORE _finishGoodbyeDrain()
    h.api.verifyOtp.mockResolvedValueOnce({
      status: "error",
      response_text: "Locked",
      audio_base64: "AAAA",
      tts_fallback: false,
      session_ended: true,
      error: { code: "auth_locked" },
    });
    await h.controller.verifyOtp("000000");
    await flushMicrotasks();
    h.timers.advance(250);
    expect(h.controller.stopSpeaking()).toBe(true);
    const otp5 = h.controller.getLatencyReport().turns.find((t) => t.turnKind === "rest_otp" && t.turnKey === "t-006");
    expect(otp5.outcome).toBe("interrupted");
    const ev5 = h.controller.getLatencyReport().rawTurnEvents["t-006"].find((e) => e.eventName === "otp.audio_stopped");
    expect(ev5?.metadata?.reason).toBe("user_stop");
  });

  it("retains _flushReasonByGen across _evictPerGenMaps() on implicit_advance immediate overflow without EOS", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t1", generationId: 1, tsMs: 100 });
    ws.serverBinary(1, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 110 });
    h.pumpPlaybackQuanta(1);

    // Stub player.handleBinaryFrame to simulate immediate overflow with implicitAdvanceFrom (accepted: false)
    const origHandle = h.player.handleBinaryFrame.bind(h.player);
    h.player.handleBinaryFrame = () => ({ accepted: false, overflowed: true, implicitAdvanceFrom: 1 });
    ws.serverBinary(2, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 120 });
    h.player.handleBinaryFrame = origHandle;

    // Even if _evictPerGenMaps(2) runs before async flushed, _flushReasonByGen MUST retain gen 1
    h.controller._evictPerGenMaps(2);
    h.controller._handlePlaybackFlushed({ cancelledGenerationId: 1, renderedSamples: 480, rampCompleted: true });

    const stopEv = h.controller.getLatencyReport().rawTurnEvents["t-001"].find((e) => e.eventName === "playback.stopped");
    expect(stopEv?.metadata?.reason).toBe("implicit_advance");
    expect(stopEv?.metadata?.ramp_completed).toBe(true);
    expect(h.controller._flushReasonByGen.has(1)).toBe(false);
  });

  it("survives React 18 StrictMode unmount/remount, deduplicates singletons, and ignores stale metrics.turn_waterfall", async () => {
    const h = makeControllerHarness();
    h.controller.dispose();
    h.controller.resetForMount();
    const ws = await bootSession(h);

    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t1", generationId: 3, tsMs: 100 });
    ws.serverJson("response.interrupted", { cancelled_generation_id: 2, active_generation_id: 3, trigger_source: "new_turn" }, { generationId: 3, tsMs: 105 });
    // Stale metrics.turn_waterfall fenced and ignored
    ws.serverJson("metrics.turn_waterfall", { mode: "llm_stream", stages_ms: { db_agent_ms: 99 } }, { turnId: "t-stale", generationId: 1, tsMs: 106 });
    // Duplicate singleton keeps first timestamp
    ws.serverJson("tts.audio_start", { provider: "mock" }, { turnId: "t1", generationId: 3, tsMs: 120 });
    h.timers.advance(50);
    ws.serverJson("tts.audio_start", { provider: "elevenlabs" }, { turnId: "t1", generationId: 3, tsMs: 170 });

    const report = h.controller.getLatencyReport();
    expect(report.counters.staleEventsIgnored).toBe(1);
    const turn = report.latestTurn;
    expect(turn.counters.duplicateEventCount).toBe(1);
    expect(turn.warnings).toContain("duplicate_event:tts.audio_start");
    expect(turn.providers.tts).toBe("mock");
  });
});

describe("M27 Waterfall Overlaps, Bottleneck & Bounded Memory", () => {
  it("computes overlaps strictly within identical clock domains and selects bottleneck safely", () => {
    const stages = [
      { id: "fe_a", clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, startOffsetMs: 0, endOffsetMs: 100, overlapsWith: [] },
      { id: "fe_b", clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, startOffsetMs: 50, endOffsetMs: 150, overlapsWith: [] },
      { id: "be_a", clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC, startOffsetMs: 20, endOffsetMs: 120, overlapsWith: [] },
    ];
    computeSameDomainOverlaps(stages);
    expect(stages[0].overlapsWith).toEqual(["fe_b"]);
    expect(stages[1].overlapsWith).toEqual(["fe_a"]);
    expect(stages[2].overlapsWith).toEqual([]);

    // Excludes user/AI speech & excludes composite agent_processing when llm_route + db_agent exist
    const b1 = selectBottleneck([
      { id: "capture_utterance", label: "speech", durationMs: 5000, clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, measurementStatus: "measured" },
      { id: "playback_render", label: "ai", durationMs: 4000, clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, measurementStatus: "measured" },
      { id: "agent_processing", label: "combined", durationMs: 900, clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC, measurementStatus: "derived" },
      { id: "llm_route", label: "route", durationMs: 120, clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED, measurementStatus: "measured" },
      { id: "db_agent", label: "db", durationMs: 300, clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED, measurementStatus: "measured" },
      { id: "tts_ttfb", label: "tts", durationMs: 180, clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED, measurementStatus: "measured" },
    ]);
    expect(b1.stageId).toBe("db_agent");

    const text = formatWaterfallText(
      buildTurnWaterfall({
        turnKey: "t-001",
        turnKind: "speech",
        connectionEpoch: 1,
        generationId: 1,
        traceId: "sess:e1:t-001",
        outcome: "completed",
        events: [],
        byName: {},
        warnings: new Set(),
        counters: {},
        droppedEventCount: 0,
      })
    );
    expect(text).toContain("Turn t-001 [speech] outcome=completed");
  });

  it("enforces MAX_TURNS_RETAINED=20 finalized-first eviction, reserved terminal slots, and MAX_WARNINGS_PER_TURN=32", () => {
    const timers = createFakeTimers(0);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);

    // First turn stays open, next 20 turns finalized
    tracker.recordVadEvent("vad.speech_start", { turn_id: "open-1", ts_ms: 1 }, 1);
    for (let i = 1; i <= 20; i += 1) {
      tracker.recordResponseEvent("turn.agent_result", { turn_id: `done-${i}`, generation_id: i, ts_ms: i * 10, payload: {} }, 1);
      tracker.recordPlaybackEvent("playback.ended", i, 1);
    }

    expect(tracker.turnOrder).toHaveLength(MAX_TURNS_RETAINED);
    expect(tracker.sessionCounters.evictedTurns).toBe(1);
    // Open turn should survive while oldest finalized turn (done-1) was evicted
    expect(tracker.turnByKey.has("t-001")).toBe(true);
    expect(tracker.turnKeyByServerTurnId.has("1:done-1")).toBe(false);
    expect(tracker.turnKeyByGeneration.has("1:1")).toBe(false);

    // Cap test: 56 normal events fill normal slots, reserved terminal slot still accepts playback.ended
    const tCap = tracker._createTurn({ turnKind: "speech", connectionEpoch: 1, generationId: 99 });
    tracker._bindGeneration(tCap, 99);
    for (let i = 0; i < MAX_NORMAL_EVENTS_PER_TURN + 5; i += 1) {
      tracker._appendTurnEvent(tCap, {
        eventName: "audio.truncated",
        generationId: 99,
        component: "frontend_player",
        stage: "playback_render",
        source: "audio_callback",
      });
    }
    expect(tCap.events.length).toBe(MAX_NORMAL_EVENTS_PER_TURN);
    expect(tCap.droppedEventCount).toBe(5);
    const termEv = tracker.recordPlaybackEvent("playback.ended", 99, 1);
    expect(termEv).not.toBeNull();
    expect(tCap.events.length).toBeLessThanOrEqual(MAX_EVENTS_PER_TURN);

    // Warnings dedup cap = 32
    for (let i = 0; i < 40; i += 1) {
      tracker._addWarning(tCap, `warn_${i}`);
      tracker._addWarning(tCap, "warn_0");
    }
    expect(tCap.warnings.size).toBe(MAX_WARNINGS_PER_TURN);
  });
});

describe("M27 Audit Remediation Regressions (M1-M4, L1-L4)", () => {
  it("M27-AUD-M1: ignores stale cough/superseded vad.speech_start, orphan turns, and late vad_barge_in on completed turns", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);
    ws.serverJson("pong", { client_ts_ms: 10, server_ts_ms: 1000 }, { tsMs: 1000 });
    const calAnchorFe = h.controller.latencyTracker.calibration.anchorFeMs;

    // Turn 1 starts at 1000 and is playing gen=1
    ws.serverJson("vad.speech_start", { vad_onset_ms: 100 }, { turnId: "t1", tsMs: 1000 });
    ws.serverJson("vad.speech_end", { vad_endpoint_ms: 300, speech_duration_ms: 200, silence_duration_ms: 100 }, { turnId: "t1", tsMs: 1200 });
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t1", generationId: 1, tsMs: 1250 });
    ws.serverBinary(1, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 1300 });
    h.pumpPlaybackQuanta(2);

    // False-alarm cough at 3000 -> superseded
    ws.serverJson("vad.speech_start", { vad_onset_ms: 500 }, { turnId: "t-cough", tsMs: 3000 });
    ws.serverJson("turn.superseded", { discarded_turn_id: "t-cough", reason: "new_turn" }, { generationId: 0, tsMs: 3050 });
    expect(h.controller.latencyTracker.lastVadSpeechStart).toBeNull();

    // Genuine barge-in at 8000 arrives interrupt_first (response.interrupted at 8010 before t3 vad.speech_start at 8000)
    h.timers.advance(7010);
    ws.serverJson(
      "response.interrupted",
      { cancelled_generation_id: 1, active_generation_id: 2, trigger_source: "vad_barge_in", reason: "barge_in" },
      { generationId: 2, tsMs: 8010 }
    );
    ws.serverJson("vad.speech_start", { vad_onset_ms: 1000 }, { turnId: "t3", tsMs: 8000 });
    h.timers.advance(15);
    h.pumpPlaybackQuanta(3);

    const report = h.controller.getLatencyReport();
    const t1 = report.turns.find((t) => t.turnId === "t1");
    const t1Stopped = report.rawTurnEvents[t1.turnKey].find((e) => e.eventName === "playback.stopped");
    const expectedFeOfT3Vad = calAnchorFe + (8000 - 1000);
    expect(t1.milestones.bargeInStopMs.valueMs).toBeCloseTo(t1Stopped.monotonicMs - expectedFeOfT3Vad, 1);

    // Repro 2: orphan turn with real playback.stopped does NOT inherit stale lastVadSpeechStart (>10s old) or a 30s-later unrelated onset
    const trk = h.controller.latencyTracker;
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-orphan", generationId: 10, tsMs: 10000 });
    ws.serverBinary(10, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 10010 });
    h.pumpPlaybackQuanta(2);
    ws.serverJson("vad.speech_start", { vad_onset_ms: 1100 }, { turnId: "t-abandoned", tsMs: 11000 });
    expect(trk.lastVadSpeechStart?.backendMonotonicMs).toBe(11000);
    h.timers.advance(15000);
    ws.serverJson(
      "response.interrupted",
      { cancelled_generation_id: 10, active_generation_id: 11, trigger_source: "vad_barge_in", reason: "barge_in" },
      { generationId: 11, tsMs: 26000 }
    );
    h.timers.advance(15);
    h.pumpPlaybackQuanta(4);
    const orphanReport = h.controller.getLatencyReport();
    const orphan = orphanReport.turns.find((t) => t.turnId === "t-orphan");
    expect(orphanReport.rawTurnEvents[orphan.turnKey].some((e) => e.eventName === "playback.stopped")).toBe(true);
    expect(trk.turnByKey.get(orphan.turnKey).bargeInVadStartBackendMs).toBeNull();
    expect(trk.pendingBargeInInterruptedTurnKey).toBe(orphan.turnKey);
    expect(orphan.milestones.bargeInStopMs).toBeNull();

    ws.serverJson("vad.speech_start", { vad_onset_ms: 4000 }, { turnId: "t-far", tsMs: 56001 });
    expect(trk.turnByKey.get(orphan.turnKey).bargeInVadStartBackendMs).toBeNull();
    expect(trk.pendingBargeInInterruptedTurnKey).toBeNull();
    expect(h.controller.getLatencyReport().turns.find((t) => t.turnId === "t-orphan").milestones.bargeInStopMs).toBeNull();

    // Late vad_barge_in on already-completed turn must NOT write bargeInVadStartBackendMs or pendingBargeInInterruptedTurnKey
    const epoch = trk.connectionEpoch;
    expect(epoch).toBe(1);
    trk.recordResponseEvent("turn.agent_result", { turn_id: "t4", generation_id: 20, ts_ms: 60000, payload: {} }, epoch);
    trk.recordPlaybackEvent("playback.ended", 20, epoch);
    const t4Before = h.controller.getLatencyReport().turns.find((t) => t.turnId === "t4");
    expect(t4Before.outcome).toBe("completed");
    ws.serverJson("vad.speech_start", { vad_onset_ms: 5000 }, { turnId: "t5", tsMs: 60050 });
    expect(trk.lastVadSpeechStart?.backendMonotonicMs).toBe(60050);
    ws.serverJson(
      "response.interrupted",
      { cancelled_generation_id: 20, active_generation_id: 21, trigger_source: "vad_barge_in", reason: "barge_in" },
      { generationId: 21, tsMs: 60080 }
    );
    expect(trk.turnByKey.get(t4Before.turnKey).bargeInVadStartBackendMs).toBeNull();
    expect(trk.pendingBargeInInterruptedTurnKey).toBeNull();
    expect(h.controller.getLatencyReport().turns.find((t) => t.turnId === "t4").outcome).toBe("completed");
  });

  it("M27-AUD-M2: preserves totalMeasurableTurnMs when metrics.turn_waterfall arrives last", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-wf", generationId: 2, tsMs: 100 });
    h.timers.advance(45);
    ws.serverBinary(2, 1, 960, { flags: FLAG_FIRST_AUDIO_CHUNK, tsMs: 145 });
    h.pumpPlaybackQuanta(2);
    h.timers.advance(55);
    ws.serverJson("tts.audio_end", { provider: "mock", chunks_sent: 1, finish_reason: "completed" }, { turnId: "t-wf", generationId: 2, tsMs: 200 });
    h.timers.advance(10);
    ws.serverJson("metrics.turn_waterfall", { mode: "llm_stream", stages_ms: { llm_route_ms: 12, db_agent_ms: 28 } }, { turnId: "t-wf", generationId: 2, tsMs: 210 });

    const wf = h.controller.getLatencyReport().latestTurn;
    expect(wf.milestones.totalMeasurableTurnMs).toBe(100);
    expect(wf.warnings).not.toContain("invalid_clock_domain");
  });

  it("M27-AUD-M3 & L1: rejects negative cancel_propagation_ms, total_ms, REST OTP total_ms, and negative stage scalars with negative_duration warnings", () => {
    const timers = createFakeTimers(0);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);

    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-neg", generation_id: 1, ts_ms: 100, payload: {} }, 1);
    tracker.recordResponseEvent("llm.response_end", { turn_id: "t-neg", generation_id: 1, ts_ms: 150, payload: { total_ms: -12 } }, 1);
    tracker.recordResponseEvent("tts.audio_end", { turn_id: "t-neg", generation_id: 1, ts_ms: 180, payload: { total_ms: -8, ttfb_ms: -10, chunks_sent: 1, finish_reason: "completed" } }, 1);
    tracker.recordResponseInterrupted({ generation_id: 2, ts_ms: 200, payload: { cancelled_generation_id: 1, trigger_source: "client_cancel", cancel_propagation_ms: -4 } }, 1);

    const wf = tracker.getSnapshot().latestTurn;
    expect(wf.milestones.cancelPropagationMs).toBeNull();
    expect(wf.milestones.backendHandoffToLlmEndMs).toBeNull();
    expect(wf.milestones.backendHandoffToTtsEndMs).toBeNull();
    expect(wf.stages.find((s) => s.id === "tts_ttfb")?.measurementStatus).toBe(MEASUREMENT_STATUS.INVALID);
    expect(wf.warnings).toContain("negative_duration");

    // REST OTP negative total_ms
    tracker.recordOtpRequestStarted("verify");
    tracker.recordOtpResponseReceived({ status: "success", tts_fallback: true, latency_ms: { total_ms: -5 } });
    tracker.finalizeInFlightOtpWithoutAudio({ ttsFallback: true });
    const otpWf = tracker.getSnapshot().latestTurn;
    expect(otpWf.milestones.backendHandoffToTtsEndMs).toBeNull();
    expect(otpWf.warnings).toContain("negative_duration");
  });

  it("M27-AUD-M4: App.css places mobile @media (max-width: 639px) waterfall overrides after base and tablet rules", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../App.css"), "utf8");
    const baseGrid = css.search(/\.vc-wf-metrics-grid\s*\{/);
    const baseRow = css.search(/\.vc-wf-row\s*\{/);
    const tabletIdx = css.lastIndexOf("@media (max-width: 1023px)");
    const mobileStart = css.lastIndexOf("@media (max-width: 639px)");
    expect(baseGrid).toBeGreaterThan(-1);
    expect(baseRow).toBeGreaterThan(-1);
    expect(tabletIdx).toBeGreaterThan(baseRow);
    expect(mobileStart).toBeGreaterThan(tabletIdx);
    const mobileBlock = css.slice(mobileStart);
    expect(mobileBlock).toContain(".vc-wf-metrics-grid");
    expect(mobileBlock).toContain("repeat(2, minmax(0, 1fr))");
    expect(mobileBlock).toContain(".vc-wf-row");
    expect(mobileBlock).toContain("grid-template-columns: 1fr");
  });

  it("M27-AUD-L2: buildSessionSummary gates calibration fields to activeEpoch", () => {
    const events = [
      { eventName: "ws.connect_started", connectionEpoch: 1, clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, monotonicMs: 10 },
      { eventName: "ws.open", connectionEpoch: 1, clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, monotonicMs: 30 },
      { eventName: "ws.session_ready", connectionEpoch: 1, clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC, monotonicMs: 50 },
    ];
    const ep2Cal = { epoch: 2, rttMs: 25, serverOffsetMs: 100, anchorFeMs: 500, anchorServerTsMs: 600 };
    const summaryEp1 = buildSessionSummary(events, ep2Cal, 1);
    expect(summaryEp1.wsHandshakeMs).toBe(20);
    expect(summaryEp1.wsReadinessMs).toBe(20);
    expect(summaryEp1.rttMs).toBeNull();
    expect(summaryEp1.serverOffsetMs).toBeNull();
    expect(summaryEp1.heartbeatEpoch).toBeNull();
    expect(summaryEp1.hasHeartbeatSync).toBe(false);
  });

  it("M27-AUD-L3: closes orphan turn on failed startCapture() and marks WS MP3 empty/decode_unavailable/decode_error as failed", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    vi.spyOn(h.player, "startCapture").mockResolvedValueOnce(false);
    expect(await h.controller.toggleMic()).toBe(false);
    expect(h.controller.latencyTracker.activeCaptureTurnKey).toBeNull();
    expect(h.controller.getLatencyReport().turns[0].outcome).toBe("interrupted");

    for (const [idx, reason] of [[1, "empty"], [2, "decode_unavailable"], [3, "decode_error"]]) {
      const genId = 10 + idx;
      ws.serverJson("turn.agent_result", { status: "success" }, { turnId: `t-mp3-${idx}`, generationId: genId, tsMs: 100 + idx * 10 });
      h.controller._handleMp3Finished({ isRestOtp: false, generationId: genId, played: false, reason, durationMs: 0 });
      expect(h.controller.getLatencyReport().turns.find((t) => t.turnId === `t-mp3-${idx}`).outcome).toBe("failed");
    }
  });

  it("M27-AUD-L4: cleans scalar pointers on eviction, rejects negative rttMs, upgrades completed->completed_truncated, and warns on uncalibrated vad_barge_in", () => {
    expect(
      estimateBackendToFrontendMs(100, 1, { epoch: 1, rttMs: -5, anchorFeMs: 100, anchorServerTsMs: 50 })
    ).toMatchObject({ feMs: null, status: MEASUREMENT_STATUS.UNAVAILABLE });

    const timers = createFakeTimers(0);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn, maxTurnsRetained: 2 });
    tracker.onEpochChange(1);

    // Uncalibrated vad_barge_in warns missing_heartbeat_sync
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-uncal", generation_id: 1, ts_ms: 100, payload: {} }, 1);
    tracker.recordResponseInterrupted({ generation_id: 2, ts_ms: 150, payload: { cancelled_generation_id: 1, trigger_source: "vad_barge_in" } }, 1);
    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-uncal-2", ts_ms: 140 }, 1);
    tracker.recordPlaybackEvent("playback.stopped", 1, 1);
    expect(tracker.getTurnWaterfall("t-001").warnings).toContain("missing_heartbeat_sync");

    // Completed -> completed_truncated on late tts.audio_end(finish_reason: "truncated")
    const t2 = tracker.turnByKey.get("t-002");
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-uncal-2", generation_id: 3, ts_ms: 200, payload: {} }, 1);
    tracker.recordPlaybackEvent("playback.ended", 3, 1);
    expect(t2.outcome).toBe("completed");
    tracker.recordResponseEvent("tts.audio_end", { turn_id: "t-uncal-2", generation_id: 3, ts_ms: 220, payload: { finish_reason: "truncated", chunks_sent: 2 } }, 1);
    expect(t2.outcome).toBe("completed_truncated");

    // Eviction clears all scalar pointers pointing at evicted turn
    tracker.activeCaptureTurnKey = "t-001";
    tracker.pendingInputEndTurnKey = "t-001";
    tracker.lastBoundSpeechTurnKey = "t-001";
    tracker.inFlightOtpTurnKey = "t-001";
    tracker.playingOtpTurnKey = "t-001";
    tracker.lastVadSpeechStart = { epoch: 1, turnKey: "t-001", backendMonotonicMs: 10 };
    tracker.pendingBargeInInterruptedTurnKey = "t-001";
    tracker._createTurn({ turnKind: "speech", connectionEpoch: 1 });
    expect(tracker.activeCaptureTurnKey).toBeNull();
    expect(tracker.pendingInputEndTurnKey).toBeNull();
    expect(tracker.lastBoundSpeechTurnKey).toBeNull();
    expect(tracker.inFlightOtpTurnKey).toBeNull();
    expect(tracker.playingOtpTurnKey).toBeNull();
    expect(tracker.lastVadSpeechStart).toBeNull();
    expect(tracker.pendingBargeInInterruptedTurnKey).toBeNull();
  });

  it("M27-AUD-L4: closes playingOtpTurnKey with preempted_by_ws on _handleFirstAudioPlayed and failed WS MP3 _handleMp3Finished", async () => {
    const h = makeControllerHarness();
    const ws = await bootSession(h);

    // Path A: _handleFirstAudioPlayed while REST OTP was stopped outside _handleBinaryFrame
    await h.controller.verifyOtp("123456");
    await flushMicrotasks();
    const otp1Key = h.controller.latencyTracker.playingOtpTurnKey;
    expect(otp1Key).toBe("t-001");
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-ws-1", generationId: 7, tsMs: 100 });
    h.player.stopActiveBufferSource();
    h.controller._handleFirstAudioPlayed({ generationId: 7 });
    expect(h.controller.latencyTracker.playingOtpTurnKey).toBeNull();
    expect(
      h.controller.getLatencyReport().rawTurnEvents[otp1Key].find((e) => e.eventName === "otp.audio_stopped")?.metadata?.reason
    ).toBe("preempted_by_ws");

    // Path B: !info.played inside _handleMp3Finished closes playingOtpTurnKey
    await h.controller.verifyOtp("222222");
    await flushMicrotasks();
    const otp2Key = h.controller.latencyTracker.playingOtpTurnKey;
    expect(otp2Key).toBe("t-003");
    ws.serverJson("turn.agent_result", { status: "success" }, { turnId: "t-ws-2", generationId: 8, tsMs: 150 });
    h.player.stopActiveBufferSource();
    h.controller._handleMp3Finished({ isRestOtp: false, generationId: 8, played: false, reason: "start_failed", durationMs: 0 });
    expect(h.controller.latencyTracker.playingOtpTurnKey).toBeNull();
    expect(
      h.controller.getLatencyReport().rawTurnEvents[otp2Key].find((e) => e.eventName === "otp.audio_stopped")?.metadata?.reason
    ).toBe("preempted_by_ws");
    expect(
      h.controller.getLatencyReport().turns.find((t) => t.turnId === "t-ws-2")?.outcome
    ).toBe("failed");
  });

  it("M27-AUD-R2-L1: getFeAnchor skips leading BACKEND_REPORTED metrics.turn_waterfall event", () => {
    const timers = createFakeTimers(500);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);

    tracker.recordServerWaterfall(
      { turn_id: "t-wf-first", generation_id: 5, ts_ms: 1000, payload: { mode: "llm_stream", stages_ms: { llm_route_ms: 15 } } },
      1
    );
    timers.advance(25);
    tracker.recordBinaryAudioChunk({ generationId: 5, seq: 1, tsMs: 1025, payload: { byteLength: 960 } }, 1, { flagFirstAudioChunk: true });
    timers.advance(10);
    tracker.recordPlaybackEvent("playback.first_audio_played", 5, 1);

    const wf = tracker.getSnapshot().latestTurn;
    expect(wf.milestones.firstAudioReceivedMs.valueMs).toBe(0);
    expect(wf.milestones.firstAudioReceivedMs.anchorEvent).toBe("tts.first_chunk_received");
    expect(wf.milestones.clientPerceivedTtfaMs.valueMs).toBe(10);
    expect(wf.milestones.clientPerceivedTtfaMs.anchorEvent).toBe("tts.first_chunk_received");
    expect(wf.warnings).not.toContain("invalid_clock_domain");
  });

  it("M27-AUD-R2-L2: preserves invalid measurementStatus and note for negative vad_utterance_span", () => {
    const timers = createFakeTimers(100);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);

    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-bad-vad", ts_ms: 100, payload: { vad_onset_ms: 400 } }, 1);
    timers.advance(20);
    tracker.recordVadEvent("vad.speech_end", { turn_id: "t-bad-vad", ts_ms: 120, payload: { vad_endpoint_ms: 200 } }, 1);

    const wf = tracker.getSnapshot().latestTurn;
    const spanStage = wf.stages.find((s) => s.id === "vad_utterance_span");
    expect(spanStage).toMatchObject({
      measurementStatus: MEASUREMENT_STATUS.INVALID,
      durationMs: null,
      note: "negative_duration",
    });
    expect(wf.warnings).toContain("negative_duration");
  });

  it("M27-AUD-R2-L3: fails closed on missing interrupt ts_ms and attributes bargeInStopMs on still-playing completed_truncated turns", () => {
    const timers = createFakeTimers(0);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);
    tracker.recordHeartbeatPong({ epoch: 1, rttMs: 10, serverOffsetMs: 0, anchorFeMs: 0, anchorServerTsMs: 1000 });

    // (a) Missing ts_ms on response.interrupted fails closed both vad_first and interrupt_first
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-nots-1", generation_id: 1, ts_ms: 1000, payload: {} }, 1);
    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-nots-vad-1", ts_ms: 1050, payload: { vad_onset_ms: 50 } }, 1);
    tracker.recordResponseInterrupted({ generation_id: 2, ts_ms: null, payload: { cancelled_generation_id: 1, trigger_source: "vad_barge_in" } }, 1);
    expect(tracker.turnByKey.get("t-001").bargeInVadStartBackendMs).toBeNull();
    expect(tracker.pendingBargeInInterruptedTurnKey).toBeNull();

    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-nots-2", generation_id: 2, ts_ms: 1100, payload: {} }, 1);
    tracker.recordResponseInterrupted({ generation_id: 3, ts_ms: null, payload: { cancelled_generation_id: 2, trigger_source: "vad_barge_in" } }, 1);
    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-nots-vad-2", ts_ms: 1150, payload: { vad_onset_ms: 100 } }, 1);
    expect(tracker.turnByKey.get("t-003").bargeInVadStartBackendMs).toBeNull();
    expect(tracker.pendingBargeInInterruptedTurnKey).toBeNull();

    // (b) Still-playing completed_truncated turn attributes bargeInStopMs while preserving completed_truncated outcome
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-trunc-play", generation_id: 4, ts_ms: 2000, payload: {} }, 1);
    tracker.recordBinaryAudioChunk({ generationId: 4, seq: 1, tsMs: 2010, payload: { byteLength: 960 } }, 1, { flagFirstAudioChunk: true });
    timers.advance(20);
    tracker.recordPlaybackEvent("playback.first_audio_played", 4, 1);
    tracker.recordResponseEvent("tts.audio_end", { turn_id: "t-trunc-play", generation_id: 4, ts_ms: 2050, payload: { finish_reason: "truncated", chunks_sent: 2 } }, 1);
    expect(tracker.turnByKey.get("t-005").outcome).toBe("completed_truncated");
    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-trunc-barge", ts_ms: 2100, payload: { vad_onset_ms: 300 } }, 1);
    timers.advance(1100);
    tracker.recordResponseInterrupted({ generation_id: 5, ts_ms: 2120, payload: { cancelled_generation_id: 4, trigger_source: "vad_barge_in" } }, 1);
    timers.advance(20);
    tracker.recordPlaybackEvent("playback.stopped", 4, 1);
    const truncWf = tracker.getTurnWaterfall("t-005");
    expect(truncWf.outcome).toBe("completed_truncated");
    expect(truncWf.milestones.bargeInStopMs).toMatchObject({ source: "vad_barge_in", measurementStatus: MEASUREMENT_STATUS.ESTIMATED });
    expect(truncWf.milestones.bargeInStopMs.valueMs).toBe(40);

    // (c) Already-ended completed_truncated turn ignores late vad_barge_in
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-trunc-done", generation_id: 6, ts_ms: 3000, payload: {} }, 1);
    tracker.recordResponseEvent("tts.audio_end", { turn_id: "t-trunc-done", generation_id: 6, ts_ms: 3020, payload: { finish_reason: "truncated", chunks_sent: 2 } }, 1);
    tracker.recordPlaybackEvent("playback.ended", 6, 1);
    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-trunc-late", ts_ms: 3050, payload: { vad_onset_ms: 400 } }, 1);
    tracker.recordResponseInterrupted({ generation_id: 7, ts_ms: 3060, payload: { cancelled_generation_id: 6, trigger_source: "vad_barge_in" } }, 1);
    expect(tracker.turnByKey.get("t-007").bargeInVadStartBackendMs).toBeNull();
    expect(tracker.pendingBargeInInterruptedTurnKey).toBeNull();
    expect(tracker.turnByKey.get("t-007").outcome).toBe("completed_truncated");
  });

  it("M27-AUD-R2-L4: gates buildSessionSummary on activeEpoch=0 and negative rttMs, rejects ts_ms===UINT32_MOD, and marks negative calibrated E2E invalid", () => {
    const ep2Cal = { epoch: 2, rttMs: 20, serverOffsetMs: 50, anchorFeMs: 100, anchorServerTsMs: 150 };
    expect(buildSessionSummary([], ep2Cal, 0)).toMatchObject({
      rttMs: null,
      serverOffsetMs: null,
      heartbeatEpoch: null,
      hasHeartbeatSync: false,
    });
    const negRttCal = { epoch: 1, rttMs: -3, serverOffsetMs: 10, anchorFeMs: 100, anchorServerTsMs: 110 };
    expect(buildSessionSummary([], negRttCal, 1)).toMatchObject({
      rttMs: null,
      hasHeartbeatSync: false,
    });

    const boundaryEv = createLatencyEvent({
      eventId: "ev-b",
      eventName: "vad.speech_start",
      monotonicMs: 10,
      wallClockMs: 1000,
      backendMonotonicMs: UINT32_MOD,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
    });
    expect(boundaryEv.backendMonotonicMs).toBeNull();

    const timers = createFakeTimers(0);
    const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
    tracker.onEpochChange(1);
    tracker.recordVadEvent("vad.speech_start", { turn_id: "t-u32", ts_ms: UINT32_MOD, payload: { vad_onset_ms: 100 } }, 1);
    expect(tracker.lastVadSpeechStart).toBeNull();

    // Negative calibrated E2E TTFA sets measurementStatus invalid and reason negative_duration
    tracker.recordHeartbeatPong({ epoch: 1, rttMs: 10, serverOffsetMs: 0, anchorFeMs: 500, anchorServerTsMs: 1000 });
    tracker.recordVadEvent("vad.speech_end", { turn_id: "t-neg-e2e", ts_ms: 1000, payload: { vad_endpoint_ms: 200 } }, 1);
    tracker.recordResponseEvent("turn.agent_result", { turn_id: "t-neg-e2e", generation_id: 9, ts_ms: 1010, payload: {} }, 1);
    timers.advance(100);
    tracker.recordPlaybackEvent("playback.first_audio_played", 9, 1);
    const negCalWf = tracker.getSnapshot().latestTurn;
    expect(negCalWf.milestones.calibratedE2eAudibleTtfaMs).toMatchObject({
      valueMs: null,
      measurementStatus: MEASUREMENT_STATUS.INVALID,
      reason: "negative_duration",
    });
    expect(negCalWf.warnings).toContain("negative_duration");
  });

  it("M28: accepts openai_compatible, openai, and gemini LLM providers and propagates metadata.provider", () => {
    for (const providerName of ["openai_compatible", "openai", "gemini"]) {
      const sanitized = sanitizeLatencyMetadata({ provider: providerName });
      expect(sanitized.provider).toBe(providerName);

      const timers = createFakeTimers(0);
      const tracker = new LatencyTracker({ nowFn: timers.nowFn, wallNowFn: timers.wallNowFn });
      tracker.onEpochChange(1);
      tracker.recordResponseEvent(
        "turn.agent_result",
        { turn_id: `t-${providerName}`, generation_id: 1, ts_ms: 100, payload: {} },
        1
      );
      tracker.recordResponseEvent(
        "llm.response_start",
        {
          turn_id: `t-${providerName}`,
          generation_id: 1,
          ts_ms: 110,
          payload: { provider: providerName, mode: "llm_stream" },
        },
        1
      );
      tracker.recordResponseEvent(
        "llm.response_end",
        {
          turn_id: `t-${providerName}`,
          generation_id: 1,
          ts_ms: 180,
          payload: { provider: providerName, ttft_ms: 25, total_ms: 70 },
        },
        1
      );
      const wf = tracker.getSnapshot().latestTurn;
      expect(wf.providers.llm).toBe(providerName);
    }
  });
});
