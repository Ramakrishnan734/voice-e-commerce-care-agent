import { describe, expect, it, vi } from "vitest";
import { PCMCaptureEngine } from "../audio/pcmCaptureProcessor.js";
import { PCMPlaybackEngine } from "../audio/pcmPlaybackProcessor.js";
import {
  StreamingAudioPlayer,
  loadWorkletModuleCached,
} from "../audio/streamingAudioPlayer.js";
import {
  CODEC_MP3,
  CODEC_PCM_S16LE_24K,
  FLAG_EOS,
  FLAG_FIRST_AUDIO_CHUNK,
  FRAME_DOWNLINK,
  buildJsonEnvelope,
  packBinaryFrame,
} from "./protocol.js";
import {
  GOODBYE_DRAIN_FALLBACK_MS,
  StreamingSessionController,
} from "./streamingSessionController.js";

function createFakeTimers() {
  let now = 0;
  let nextId = 1;
  const timeouts = new Map();
  const intervals = new Map();
  return {
    nowFn: () => now,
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

function makeHarness(options = {}) {
  const timers = createFakeTimers();
  const sockets = [];
  const contexts = [];
  const playbackEngines = [];
  const captureEngines = [];
  const bufferSources = [];
  const trackStops = [];
  const addModuleGates = [];

  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      this.binaryType = "";
      this.sent = [];
      this.closedWith = null;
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
      if (code !== 1000 && (code < 3000 || code > 4999)) {
        const err = new Error(`Invalid close code ${code}`);
        err.name = "InvalidAccessError";
        throw err;
      }
      this.closedWith = { code, reason };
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
        sessionId: "sess-1",
        seq: extra.seq ?? 1,
        tsMs: extra.tsMs ?? 10,
        generationId: extra.generationId ?? 0,
        turnId: extra.turnId ?? null,
        responseId: extra.responseId ?? null,
        payload,
      });
      this.onmessage?.({ data: raw });
    }
    serverBinary(frameParams) {
      const packed = packBinaryFrame({
        frameType: FRAME_DOWNLINK,
        codec: CODEC_PCM_S16LE_24K,
        tsMs: 10,
        ...frameParams,
      });
      this.onmessage?.({ data: packed.buffer.slice(packed.byteOffset, packed.byteOffset + packed.byteLength) });
    }
    serverClose(code = 1006, reason = "") {
      this.readyState = 3;
      this.onclose?.({ code, reason });
    }
    parsedSentJson() {
      return this.sent.filter((s) => typeof s === "string").map((s) => JSON.parse(s));
    }
  }

  class FakeAudioContext {
    constructor() {
      this.sampleRate = options.sampleRate ?? 48000;
      this.state = options.initialAudioState ?? "running";
      this.currentTime = 0;
      this.baseLatency = 0.01;
      this.outputLatency = 0.02;
      this.onstatechange = null;
      this.closed = false;
      this.destination = { id: "dest" };
      this.addModuleCalls = [];
      this.audioWorklet = {
        addModule: (url) => {
          this.addModuleCalls.push(url);
          if (options.failAddModuleOnce && this.addModuleCalls.length === 1) {
            return Promise.reject(new Error("transient network failure"));
          }
          if (options.deferAddModule) {
            return new Promise((resolve, reject) => {
              addModuleGates.push({ url, resolve, reject });
            });
          }
          return Promise.resolve();
        },
      };
      contexts.push(this);
    }
    resume() {
      if (options.staySuspended) return Promise.resolve();
      this.state = "running";
      this.onstatechange?.();
      return Promise.resolve();
    }
    setState(next) {
      this.state = next;
      this.onstatechange?.();
    }
    close() {
      this.closed = true;
      this.state = "closed";
      return Promise.resolve();
    }
    createGain() {
      return {
        gain: { value: 1 },
        connectedTo: null,
        disconnected: false,
        connect(target) {
          this.connectedTo = target;
        },
        disconnect() {
          this.disconnected = true;
        },
      };
    }
    createAnalyser() {
      return {
        fftSize: 64,
        frequencyBinCount: 32,
        disconnected: false,
        connect() {},
        disconnect() {
          this.disconnected = true;
        },
        getByteFrequencyData(arr) {
          arr.fill(100);
        },
      };
    }
    createMediaStreamSource() {
      return {
        disconnected: false,
        connect() {},
        disconnect() {
          this.disconnected = true;
        },
      };
    }
    createBufferSource() {
      const src = {
        buffer: null,
        started: false,
        stopped: false,
        disconnected: false,
        onended: null,
        connect() {},
        disconnect() {
          this.disconnected = true;
        },
        start() {
          this.started = true;
        },
        stop() {
          this.stopped = true;
        },
      };
      bufferSources.push(src);
      return src;
    }
    decodeAudioData(buf) {
      if (options.decodeAudioData) return options.decodeAudioData(buf);
      return Promise.resolve({ duration: 1.0, length: 48000, sampleRate: 48000 });
    }
  }

  class FakeAudioWorkletNode {
    constructor(ctx, name, opts) {
      this.ctx = ctx;
      this.name = name;
      this.opts = opts;
      this.onprocessorerror = null;
      this.disconnected = false;
      this.portClosed = false;
      this.port = {
        onmessage: null,
        close: () => {
          this.portClosed = true;
        },
        postMessage: (msg) => {
          if (this.engine) {
            this.engine.handleMessage(msg);
          }
        },
      };
      if (name === "pcm-playback-processor") {
        this.engine = new PCMPlaybackEngine({
          sampleRate: ctx.sampleRate,
          postMessage: (msg) => this.port.onmessage?.({ data: msg }),
        });
        playbackEngines.push({ node: this, engine: this.engine });
      } else {
        this.engine = new PCMCaptureEngine({
          inputSampleRate: ctx.sampleRate,
          connectionEpoch: opts?.processorOptions?.connectionEpoch ?? 0,
          postMessage: (msg) => this.port.onmessage?.({ data: msg }),
        });
        captureEngines.push({ node: this, engine: this.engine });
      }
    }
    connect() {}
    disconnect() {
      this.disconnected = true;
    }
  }

  const fakeMediaDevices = {
    getUserMedia: vi.fn().mockImplementation(async () => {
      const track = {
        onended: null,
        stop: () => trackStops.push(true),
      };
      return {
        getTracks: () => [track],
        getAudioTracks: () => [track],
      };
    }),
  };

  const api = {
    checkHealth: vi.fn().mockResolvedValue({ ok: true, status: "ok" }),
    startSession: vi.fn().mockResolvedValue({ session_id: "sess-1" }),
    verifyOtp: vi.fn().mockResolvedValue({
      status: "success",
      response_text: "Verified!",
      tts_fallback: false,
      audio_base64: options.otpAudioBase64 ?? null,
      structured_data: {},
    }),
    resendOtp: vi.fn().mockResolvedValue({
      status: "otp_required",
      response_text: "Code resent",
      tts_fallback: true,
      structured_data: { otp_required: true, cooldown_remaining_seconds: 30 },
    }),
    endSession: vi.fn().mockResolvedValue(true),
    ...options.api,
  };

  const controller = new StreamingSessionController({
    api,
    nowFn: timers.nowFn,
    setTimeoutFn: timers.setTimeoutFn,
    clearTimeoutFn: timers.clearTimeoutFn,
    rafFn: (cb) => timers.setTimeoutFn(cb, 0),
    cancelRafFn: (id) => timers.clearTimeoutFn(id),
    wsOptions: {
      WebSocketCtor: FakeWebSocket,
      apiBase: "http://127.0.0.1:8000",
      nowFn: timers.nowFn,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      setTimeoutFn: timers.setTimeoutFn,
      clearTimeoutFn: timers.clearTimeoutFn,
    },
    playerOptions: {
      AudioContextCtor: FakeAudioContext,
      AudioWorkletNodeCtor: FakeAudioWorkletNode,
      mediaDevices: fakeMediaDevices,
      playbackWorkletUrl: "file:///fake/pcmPlaybackProcessor.js",
      captureWorkletUrl: "file:///fake/pcmCaptureProcessor.js",
      maxMp3Bytes: options.maxMp3Bytes,
    },
  });

  function renderPlayback(quanta = 10) {
    const pe = playbackEngines.at(-1)?.engine;
    if (!pe) return;
    for (let i = 0; i < quanta; i += 1) {
      pe.process([[new Float32Array(128), new Float32Array(128)]], i * 0.002);
    }
  }

  function makePcmPayload(samples = 480, value = 0.5) {
    const out = new Uint8Array(samples * 2);
    const dv = new DataView(out.buffer);
    const int16 = Math.round(value * 32767);
    for (let i = 0; i < samples; i += 1) dv.setInt16(i * 2, int16, true);
    return out;
  }

  return {
    timers,
    sockets,
    contexts,
    playbackEngines,
    captureEngines,
    bufferSources,
    trackStops,
    addModuleGates,
    fakeMediaDevices,
    api,
    controller,
    renderPlayback,
    makePcmPayload,
  };
}

async function flushMicrotasks(n = 6) {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
}

describe("M26 Tier 2 simulated streaming integration", () => {
  it("executes full M25 barge-in cycle: play -> interrupted -> 5ms ramp -> playback_stopped -> late gen=1 dropped -> gen=3 plays", async () => {
    const h = makeHarness();
    await h.controller.startCall();
    await flushMicrotasks();

    // AudioContext created synchronously before startSession awaited
    expect(h.contexts.length).toBe(1);
    const ws = h.sockets[0];
    ws.serverOpen();

    // session.start omits optional provider overrides when unconfigured
    const startEvt = ws.parsedSentJson().find((m) => m.type === "session.start");
    expect(startEvt.payload.stt_provider).toBeUndefined();
    expect(startEvt.payload.tts_provider).toBeUndefined();

    ws.serverJson("session.ready", {
      active_generation_id: 0,
      tts_streaming: true,
      max_binary_bytes: 65536,
      max_json_bytes: 32768,
    });

    ws.serverBinary({ generationId: 1, seq: 1, flags: FLAG_FIRST_AUDIO_CHUNK, payload: h.makePcmPayload(960, 0.6) });
    h.renderPlayback(2);
    expect(h.controller.state.uiState).toBe("speaking");
    expect(ws.parsedSentJson().some((m) => m.type === "metrics.playback_ack" && m.payload.event === "first_audio_played")).toBe(true);

    // Server M25 VAD barge-in: G=1 -> fence 2, Turn N+1 on G=3
    ws.serverJson("response.interrupted", {
      cancelled_generation_id: 1,
      active_generation_id: 2,
      trigger_source: "vad_barge_in",
    });
    expect(h.playbackEngines[0].engine.state).toBe("RAMPING_DOWN");
    h.renderPlayback(3);
    expect(ws.parsedSentJson().some((m) => m.type === "metrics.playback_ack" && m.payload.event === "playback_stopped" && m.payload.generation_id === 1)).toBe(true);

    // Late gen=1 frame rejected
    ws.serverBinary({ generationId: 1, seq: 2, payload: h.makePcmPayload(480, 0.9) });
    expect(h.controller.player.queue.staleDroppedChunks).toBeGreaterThanOrEqual(1);

    // Gen=3 plays cleanly
    ws.serverBinary({ generationId: 3, seq: 3, flags: FLAG_FIRST_AUDIO_CHUNK, payload: h.makePcmPayload(960, -0.4) });
    h.renderPlayback(2);
    expect(h.controller.state.uiState).toBe("speaking");
  });

  it("handles server ping echo, reconnect epoch reset, non-reconnectable codes, and !didOpenOnce retry cap", async () => {
    const h = makeHarness();
    await h.controller.startCall();
    await flushMicrotasks();
    const ws1 = h.sockets[0];
    ws1.serverOpen();
    ws1.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });

    // Server-initiated ping echoes server_ts_ms as client_ts_ms
    ws1.serverJson("ping", { server_ts_ms: 4321 });
    const pong = ws1.parsedSentJson().find((m) => m.type === "pong");
    expect(pong.payload.client_ts_ms).toBe(4321);

    // Seed active state then drop with abnormal 1006 -> reconnects and resets epoch
    ws1.serverBinary({ generationId: 2, seq: 1, payload: h.makePcmPayload(480, 0.3) });
    ws1.serverClose(1006);
    h.timers.advance(500);
    expect(h.sockets.length).toBe(2);
    expect(h.controller.player.queue.activeGenerationId).toBe(0);
    expect(h.controller.player.queue.minAcceptedGenerationId).toBe(0);

    // 1009 close never reconnects
    h.sockets[1].serverClose(1009);
    h.timers.advance(5000);
    expect(h.sockets.length).toBe(2);

    // Fresh call failing pre-open allows at most 1 retry
    const h2 = makeHarness();
    await h2.controller.startCall();
    await flushMicrotasks();
    h2.sockets[0].serverClose(1006);
    h2.timers.advance(500);
    expect(h2.sockets.length).toBe(2);
    h2.sockets[1].serverClose(1006);
    h2.timers.advance(5000);
    expect(h2.sockets.length).toBe(2);
  });

  it("handles pre-init addModule cancellation, suspended flush, and mid-ramp onstatechange suspend", async () => {
    const h = makeHarness({ deferAddModule: true, staySuspended: true, initialAudioState: "suspended" });
    await h.controller.startCall();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    ws.serverJson("response.interrupted", { cancelled_generation_id: 2, active_generation_id: 3 });

    // Resolve addModule AFTER response.interrupted -> node receives latest fence=3
    h.addModuleGates[0].resolve();
    await flushMicrotasks(10);
    expect(h.playbackEngines[0].engine.minAcceptedGenerationId).toBe(3);

    // Mid-ramp suspend sends immediate flush
    const h2 = makeHarness();
    await h2.controller.startCall();
    await flushMicrotasks();
    h2.sockets[0].serverOpen();
    h2.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    h2.sockets[0].serverBinary({ generationId: 1, seq: 1, payload: h2.makePcmPayload(960, 0.7) });
    h2.renderPlayback(2);
    h2.sockets[0].serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    expect(h2.playbackEngines[0].engine.state).toBe("RAMPING_DOWN");
    h2.contexts[0].setState("suspended");
    expect(h2.playbackEngines[0].engine.state).toBe("IDLE");
  });

  it("preserves playback during goodbye drain until drained or 12s timer, and exits immediately on non-worklet paths", async () => {
    const h = makeHarness();
    await h.controller.startCall();
    await flushMicrotasks();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    ws.serverJson("turn.agent_result", { status: "ended", session_ended: true }, { generationId: 1 });
    ws.serverBinary({ generationId: 1, seq: 1, payload: h.makePcmPayload(960, 0.3) });
    ws.serverBinary({ generationId: 1, seq: 2, flags: FLAG_EOS, payload: new Uint8Array(0) });
    ws.serverJson("session.ended", { reason: "goodbye" });

    // WS closed, playback AudioContext kept alive while draining
    expect(h.contexts[0].closed).toBe(false);
    expect(h.controller.state.uiState).not.toBe("ended");
    h.timers.advance(GOODBYE_DRAIN_FALLBACK_MS);
    expect(h.contexts[0].closed).toBe(true);
    expect(h.controller.state.uiState).toBe("ended");

    // Non-worklet goodbye path (!tts_streaming) finishes immediately without 12s wait
    const h2 = makeHarness();
    await h2.controller.startCall();
    await flushMicrotasks();
    h2.sockets[0].serverOpen();
    h2.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: false });
    h2.sockets[0].serverJson("turn.agent_result", { status: "ended", session_ended: true }, { generationId: 1 });
    h2.sockets[0].serverJson("llm.response_end", { full_text: "Goodbye!", total_ms: 100 }, { generationId: 1 });
    h2.sockets[0].serverJson("session.ended", { reason: "goodbye" });
    expect(h2.contexts[0].closed).toBe(true);
    expect(h2.controller.state.uiState).toBe("ended");
  });

  it("fences turn/LLM/TTS events, matches turn.superseded by discarded_turn_id, merges response_text ONCE for OTP, and respects tts_fallback boolean", async () => {
    const h = makeHarness();
    await h.controller.startCall();
    await flushMicrotasks();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 2, tts_streaming: true });

    // Stale turn.agent_result (gen=1 < 2) ignored
    ws.serverJson("turn.agent_result", { status: "otp_required", structured_data: { otp_required: true } }, { generationId: 1 });
    expect(h.controller.state.otpState.active).toBe(false);

    // Valid OTP turn: turn.agent_result must NOT bump challengeNonce yet
    ws.serverJson(
      "turn.agent_result",
      { status: "otp_required", structured_data: { otp_required: true, mobile_number_masked: "******3210" } },
      { generationId: 2, turnId: "t-2" }
    );
    expect(h.controller.state.otpState.challengeNonce).toBe(0);
    ws.serverJson("llm.response_start", { mode: "deterministic" }, { generationId: 2 });
    ws.serverJson("llm.token", { delta: "Enter ", index: 0 }, { generationId: 2 });
    ws.serverJson("llm.response_end", { full_text: "Enter your 6-digit code.", total_ms: 120 }, { generationId: 2 });
    expect(h.controller.state.otpState.active).toBe(true);
    expect(h.controller.state.otpState.challengeNonce).toBe(1);

    // text_truncated with tts_fallback: false must NOT mark fallback: true
    ws.serverJson("tts.audio_end", { finish_reason: "truncated", tts_fallback: false, chunks_sent: 1 }, { generationId: 2 });
    const msg = h.controller.state.messages.find((m) => m.generationId === 2);
    expect(msg.fallback).toBe(false);

    // Clear gen=2 via normal fallback completion so activeGenerationId resets automatically (M26-AUD-M1)
    ws.serverJson("tts.audio_end", { finish_reason: "fallback", tts_fallback: true, chunks_sent: 0 }, { generationId: 2 });
    expect(h.controller.activeGenerationId).toBe(0);

    // turn.superseded matches discarded_turn_id without manual activeGenerationId hack
    ws.serverJson("vad.speech_end", {}, { turnId: "t-3" });
    ws.serverJson("turn.superseded", { discarded_turn_id: "t-999" }, { generationId: 3 });
    expect(h.controller.state.uiState).toBe("processing");
    ws.serverJson("turn.superseded", { discarded_turn_id: "t-3" }, { generationId: 3 });
    expect(h.controller.state.uiState).toBe("idle");

    // Recoverable session.error displays warning without fatal error UI
    ws.serverJson("session.error", { code: "cancel_rate_limited", message: "Slow down", recoverable: true });
    expect(h.controller.state.warningMessage).toBe("Slow down");
    expect(h.controller.state.uiState).not.toBe("error");
  });

  it("handles bounded 2 MiB MP3 decode, post-await cancel fence, decodeAudioData rejection fallback, and REST OTP coordination", async () => {
    let resolveDecode;
    const h = makeHarness({
      maxMp3Bytes: 10,
      decodeAudioData: () => new Promise((resolve) => { resolveDecode = resolve; }),
    });
    await h.controller.startCall();
    await flushMicrotasks();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });

    ws.serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 1, payload: new Uint8Array([1, 2, 3, 4, 5, 6]) });
    ws.serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 2, payload: new Uint8Array([7, 8, 9, 10, 11, 12]), flags: FLAG_EOS });
    expect(h.controller.state.messages.find((m) => m.generationId === 1)?.warning).toMatch(/truncated/i);

    // Cancel BEFORE decodeAudioData resolves -> post-await fence skips starting AudioBufferSourceNode
    ws.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    resolveDecode({ duration: 1.0 });
    await flushMicrotasks(8);
    expect(h.bufferSources.length).toBe(0);

    // Rejection falls back cleanly to text-only warning
    const hErr = makeHarness({
      decodeAudioData: () => Promise.reject(new Error("bad mp3")),
    });
    await hErr.controller.startCall();
    await flushMicrotasks();
    hErr.sockets[0].serverOpen();
    hErr.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    hErr.sockets[0].serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 1, payload: new Uint8Array([0xff, 0xfb]), flags: FLAG_EOS });
    await flushMicrotasks(8);
    expect(hErr.controller.state.warningMessage).toMatch(/decoding failed/i);

    // REST OTP verify cancels active WS gen first and invokes REST verify
    const hOtp = makeHarness({ otpAudioBase64: btoa("abc") });
    await hOtp.controller.startCall();
    await flushMicrotasks();
    hOtp.sockets[0].serverOpen();
    hOtp.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    hOtp.controller.activeGenerationId = 2;
    await hOtp.controller.verifyOtp("004912");
    expect(hOtp.sockets[0].parsedSentJson().some((m) => m.type === "response.cancel" && m.payload.reason === "otp_submit")).toBe(true);
    expect(hOtp.api.verifyOtp).toHaveBeenCalledTimes(1);
    expect(hOtp.bufferSources.length).toBe(1);
    expect(hOtp.controller.state.uiState).toBe("speaking");
    hOtp.bufferSources[0].onended();
    expect(hOtp.controller.state.uiState).toBe("idle");
  });

  it("evicts failed addModule cache entries, retries processorerror once, debounces Stop, and cleans up worklets on dispose (H3)", async () => {
    const h = makeHarness({ failAddModuleOnce: true });
    const ctx = h.controller.player.unlockOnUserGesture();
    await expect(loadWorkletModuleCached(ctx, "file:///bad.js")).rejects.toThrow("transient");
    await expect(loadWorkletModuleCached(ctx, "file:///bad.js")).resolves.toBeUndefined();

    // Processor error: 1 retry succeeds, 2nd error surfaces warning
    const h2 = makeHarness();
    await h2.controller.startCall();
    await flushMicrotasks();
    h2.sockets[0].serverOpen();
    h2.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    h2.playbackEngines[0].node.onprocessorerror();
    await flushMicrotasks(8);
    expect(h2.playbackEngines.length).toBe(2);
    h2.playbackEngines[1].node.onprocessorerror();
    expect(h2.controller.state.warningMessage).toMatch(/playback engine/i);

    // Double-Stop guard + debounce
    h2.controller.activeGenerationId = 5;
    expect(h2.controller.stopSpeaking()).toBe(true);
    expect(h2.controller.stopSpeaking()).toBe(false);
    h2.timers.advance(250);
    expect(h2.controller.stopSpeaking()).toBe(false);

    // StrictMode unmount -> remount cleanup sends shutdown with matching epoch (M26-AUD-H3)
    await h2.controller.toggleMic();
    await flushMicrotasks(6);
    h2.controller.dispose();
    expect(h2.trackStops.length).toBe(1);
    expect(h2.contexts[0].closed).toBe(true);
    expect(h2.playbackEngines[1].engine.state).toBe("SHUTDOWN");
    expect(h2.captureEngines[0].engine.shutdownFlag).toBe(true);
    h2.controller.resetForMount();
    expect(h2.controller.disposed).toBe(false);
  });

  it("M26-AUD-H1/L4 regression: fatal version/size frames close with code 1000 and session.ready caps are clamped", async () => {
    const h = makeHarness();
    await h.controller.startCall();
    await flushMicrotasks();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", {
      active_generation_id: 0,
      tts_streaming: true,
      max_binary_bytes: 999999999,
      max_json_bytes: 999999999,
    });
    expect(h.controller.wsClient.maxBinaryBytes).toBe(65536);
    expect(h.controller.wsClient.maxJsonBytes).toBe(32768);

    // Wrong JSON version closes cleanly with 1000 (no InvalidAccessError)
    ws.onmessage({ data: JSON.stringify({ v: 1, type: "ping", session_id: "sess-1", generation_id: 0, seq: 1, ts_ms: 0, payload: {} }) });
    expect(ws.closedWith.code).toBe(1000);
    expect(ws.closedWith.reason).toBe("unsupported_version");
  });

  it("M26-AUD-H2 regression: duplicate delayed response.interrupted does not disrupt playing Turn N+1", async () => {
    const h = makeHarness();
    await h.controller.startCall();
    await flushMicrotasks();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });

    ws.serverBinary({ generationId: 1, seq: 1, payload: h.makePcmPayload(960, 0.5) });
    h.renderPlayback(2);
    ws.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    h.renderPlayback(3);

    ws.serverBinary({ generationId: 3, seq: 2, payload: h.makePcmPayload(1200, 0.4) });
    h.renderPlayback(2);
    expect(h.playbackEngines[0].engine.state).toBe("PLAYING");
    const stopsBefore = ws.parsedSentJson().filter((m) => m.type === "metrics.playback_ack" && m.payload.event === "playback_stopped").length;

    // Duplicate delayed interrupt for gen=1 arrives while gen=3 plays
    ws.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    expect(h.playbackEngines[0].engine.state).toBe("PLAYING");
    const stopsAfter = ws.parsedSentJson().filter((m) => m.type === "metrics.playback_ack" && m.payload.event === "playback_stopped").length;
    expect(stopsAfter).toBe(stopsBefore);
  });

  it("M26-AUD-H4/M3/L6 regression: MP3 FLAG_EOS + tts.audio_end never emits eos_noop, sends playback_ended, avoids splice, and fences catch", async () => {
    let rejectStale;
    const h = makeHarness({
      maxMp3Bytes: 10,
      decodeAudioData: () => Promise.resolve({ duration: 1.5, length: 72000, sampleRate: 48000 }),
    });
    await h.controller.startCall();
    await flushMicrotasks();
    const ws = h.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });

    const seen = [];
    const origDecode = h.contexts[0].decodeAudioData.bind(h.contexts[0]);
    h.contexts[0].decodeAudioData = (buf) => {
      seen.push(Array.from(new Uint8Array(buf)));
      return origDecode(buf);
    };

    // 6 B + 6 B (overflow sets truncated=true) + 2 B (must NOT be spliced!) + EOS
    ws.serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 1, payload: new Uint8Array([1, 2, 3, 4, 5, 6]) });
    ws.serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 2, payload: new Uint8Array([7, 8, 9, 10, 11, 12]) });
    ws.serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 3, payload: new Uint8Array([99, 100]), flags: FLAG_EOS });
    expect(seen[0]).toEqual([1, 2, 3, 4, 5, 6]);

    // tts.audio_end arrives after FLAG_EOS -> must NOT send eos to PCM worklet or emit eos_noop
    ws.serverJson("tts.audio_end", { finish_reason: "completed", tts_fallback: false, chunks_sent: 3 }, { generationId: 1 });
    await flushMicrotasks(8);
    expect(h.bufferSources.length).toBe(1);
    expect(h.controller.state.uiState).toBe("speaking");
    h.bufferSources[0].onended();
    expect(
      ws.parsedSentJson().some((m) => m.type === "metrics.playback_ack" && m.payload.event === "playback_ended" && m.payload.generation_id === 1 && m.payload.played_ms === 1500)
    ).toBe(true);

    // Post-cancel decodeAudioData rejection emits zero warning
    const hReject = makeHarness({
      decodeAudioData: () => new Promise((_, reject) => { rejectStale = reject; }),
    });
    await hReject.controller.startCall();
    await flushMicrotasks();
    hReject.sockets[0].serverOpen();
    hReject.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    hReject.sockets[0].serverBinary({ codec: CODEC_MP3, generationId: 1, seq: 1, payload: new Uint8Array([0xff, 0xfb]), flags: FLAG_EOS });
    hReject.sockets[0].serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    rejectStale(new Error("late decode fail"));
    await flushMicrotasks(8);
    expect(hReject.controller.state.warningMessage).toBe("");
  });

  it("M26-AUD-M2/M4/M5/M6/L1/L2 regression: OTP lockout audio drain, mid-ramp suspend cancelledGen, mic flush_ack & cancel, rejected dup goodbye drain", async () => {
    // M2: REST OTP session_ended + audio_base64 keeps AudioContext alive until onended
    const hOtpEnd = makeHarness({
      otpAudioBase64: btoa("bye"),
      api: {
        verifyOtp: vi.fn().mockResolvedValue({
          status: "business_rule_violation",
          response_text: "Account locked.",
          error: { code: "auth_locked" },
          session_ended: true,
          tts_fallback: false,
          audio_base64: btoa("bye"),
          structured_data: { locked: true },
        }),
      },
    });
    await hOtpEnd.controller.startCall();
    await flushMicrotasks();
    hOtpEnd.sockets[0].serverOpen();
    hOtpEnd.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    await hOtpEnd.controller.verifyOtp("999999");
    expect(hOtpEnd.contexts[0].closed).toBe(false);
    expect(hOtpEnd.controller.state.uiState).toBe("speaking");
    hOtpEnd.bufferSources[0].onended();
    expect(hOtpEnd.contexts[0].closed).toBe(true);
    expect(hOtpEnd.controller.state.uiState).toBe("ended");

    // M4: Mid-ramp suspend preserves Turn N+1 and reports cancelledGenerationId=1 (not 3!)
    const hSuspend = makeHarness();
    await hSuspend.controller.startCall();
    await flushMicrotasks();
    const wsS = hSuspend.sockets[0];
    wsS.serverOpen();
    wsS.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    wsS.serverBinary({ generationId: 1, seq: 1, payload: hSuspend.makePcmPayload(960, 0.7) });
    hSuspend.renderPlayback(2);
    wsS.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    wsS.serverBinary({ generationId: 3, seq: 2, payload: hSuspend.makePcmPayload(960, -0.4) });
    hSuspend.contexts[0].setState("suspended");
    const stopAcks = wsS.parsedSentJson().filter((m) => m.type === "metrics.playback_ack" && m.payload.event === "playback_stopped");
    expect(stopAcks.at(-1).payload.generation_id).toBe(1);
    expect(hSuspend.playbackEngines[0].engine.bufferedSamples).toBeGreaterThan(0);

    // M5 + L2: cancelMicInput discards tail without audio.input.end; toggleMic off waits for flush_ack
    const hMic = makeHarness();
    await hMic.controller.startCall();
    await flushMicrotasks();
    hMic.sockets[0].serverOpen();
    hMic.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    await hMic.controller.toggleMic();
    await flushMicrotasks(6);
    hMic.captureEngines[0].engine.process([[new Float32Array(200).fill(0.2)]]);
    hMic.controller.cancelMicInput();
    expect(hMic.sockets[0].parsedSentJson().some((m) => m.type === "audio.input.end")).toBe(false);

    await hMic.controller.toggleMic();
    await flushMicrotasks(6);
    hMic.captureEngines[0].engine.process([[new Float32Array(200).fill(0.3)]]);
    await hMic.controller.toggleMic();
    const sent = hMic.sockets[0].sent;
    const endIdx = sent.findIndex((x) => typeof x === "string" && x.includes('"audio.input.end"'));
    const lastBinIdx = sent.map((x, i) => (typeof x !== "string" ? i : -1)).filter((i) => i >= 0).at(-1);
    expect(lastBinIdx).toBeGreaterThanOrEqual(0);
    expect(endIdx).toBeGreaterThan(lastBinIdx);

    // M5: session.ended during pending getUserMedia does not enable mic
    let resolveMic;
    const hRace = makeHarness({
      api: undefined,
    });
    hRace.fakeMediaDevices.getUserMedia.mockImplementationOnce(
      () => new Promise((resolve) => { resolveMic = resolve; })
    );
    await hRace.controller.startCall();
    await flushMicrotasks();
    hRace.sockets[0].serverOpen();
    hRace.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    const micPromise = hRace.controller.toggleMic();
    hRace.sockets[0].serverJson("turn.agent_result", { status: "ended", session_ended: true }, { generationId: 1 });
    hRace.sockets[0].serverJson("session.ended", { reason: "goodbye" });
    const stoppedTracks = [];
    resolveMic({ getTracks: () => [{ stop: () => stoppedTracks.push(true), onended: null }], getAudioTracks: () => [] });
    await micPromise;
    expect(hRace.controller.state.isMicActive).toBe(false);
    expect(stoppedTracks.length).toBe(1);

    // M6 + L1: Rejected duplicate binary frame does not stall goodbye drain; resampler resets on drain
    const hDup = makeHarness();
    await hDup.controller.startCall();
    await flushMicrotasks();
    hDup.sockets[0].serverOpen();
    hDup.sockets[0].serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    hDup.sockets[0].serverBinary({ generationId: 1, seq: 1, flags: FLAG_EOS, payload: hDup.makePcmPayload(960, 0.2) });
    hDup.renderPlayback(16);
    expect(hDup.controller.player.resampler.hasStarted).toBe(false);
    hDup.sockets[0].serverJson("turn.agent_result", { status: "ended", session_ended: true }, { generationId: 2 });
    // Duplicate seq=1 for gen=2 must be rejected and NOT added to hasActiveAudioForGen
    hDup.sockets[0].serverBinary({ generationId: 2, seq: 1, payload: hDup.makePcmPayload(480, 0.2) });
    hDup.sockets[0].serverJson("session.ended", { reason: "goodbye" });
    expect(hDup.contexts[0].closed).toBe(true);
    expect(hDup.controller.state.uiState).toBe("ended");
  });

  it("verifies non-reconnectable close codes (1000, 1008, 4003, 4004, 4029), rAF token batching, and devMockOtp expiry clear", async () => {
    for (const code of [1000, 1008, 4003, 4004, 4029]) {
      const h = makeHarness();
      await h.controller.startCall();
      await flushMicrotasks();
      h.sockets[0].serverOpen();
      h.sockets[0].serverClose(code);
      h.timers.advance(5000);
      expect(h.sockets.length).toBe(1);
    }

    const hTok = makeHarness();
    await hTok.controller.startCall();
    await flushMicrotasks();
    const ws = hTok.sockets[0];
    ws.serverOpen();
    ws.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    hTok.controller.setDevMockOtp("123456");
    ws.serverJson("turn.agent_result", { status: "otp_required", error: { code: "otp_expired" }, structured_data: { otp_required: true } }, { generationId: 1 });
    ws.serverJson("llm.response_start", { mode: "llm_stream" }, { generationId: 1 });
    ws.serverJson("llm.token", { delta: "Code ", index: 0 }, { generationId: 1 });
    ws.serverJson("llm.token", { delta: "expired.", index: 1 }, { generationId: 1 });
    hTok.timers.advance(10);
    expect(hTok.controller.state.messages.find((m) => m.generationId === 1)?.text).toBe("Code expired.");
    ws.serverJson("llm.response_end", { full_text: "Code expired.", total_ms: 50 }, { generationId: 1 });
    expect(hTok.controller.state.devMockOtp).toBeNull();
  });

  it("plan-review polish: duplicate and delayed response.interrupted preserve speaking state and Turn 2 playback", async () => {
    // Case 1: duplicate response.interrupted(1, 2) while Turn 2 (gen=3) is speaking
    const hDup = makeHarness();
    await hDup.controller.startCall();
    await flushMicrotasks();
    const ws1 = hDup.sockets[0];
    ws1.serverOpen();
    ws1.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    ws1.serverBinary({ generationId: 1, seq: 1, payload: hDup.makePcmPayload(960, 0.3) });
    hDup.renderPlayback(4);
    expect(hDup.controller.state.uiState).toBe("speaking");

    ws1.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    ws1.serverBinary({ generationId: 3, seq: 2, payload: hDup.makePcmPayload(1920, 0.25) });
    hDup.renderPlayback(8);
    expect(hDup.controller.state.uiState).toBe("speaking");
    expect(hDup.controller.player.playbackState).toBe("playing");

    const sentBeforeDup = ws1.sent.length;
    ws1.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    expect(hDup.controller.state.uiState).toBe("speaking");
    expect(hDup.controller.player.playbackState).toBe("playing");
    const dupStoppedAcks = ws1.sent
      .slice(sentBeforeDup)
      .filter((x) => typeof x === "string" && x.includes("playback_stopped"));
    expect(dupStoppedAcks).toHaveLength(0);

    // Case 2: delayed response.interrupted(1, 2) while gen=3 plays with minAcceptedGenerationId=0
    const hLate = makeHarness();
    await hLate.controller.startCall();
    await flushMicrotasks();
    const ws2 = hLate.sockets[0];
    ws2.serverOpen();
    ws2.serverJson("session.ready", { active_generation_id: 0, tts_streaming: true });
    // Turn 2 (gen=3) starts playback before delayed response.interrupted(1, 2) arrives
    ws2.serverBinary({ generationId: 3, seq: 1, payload: hLate.makePcmPayload(1920, 0.2) });
    hLate.renderPlayback(8);
    expect(hLate.controller.player.queue.minAcceptedGenerationId).toBe(0);
    expect(hLate.controller.state.uiState).toBe("speaking");
    expect(hLate.controller.player.playbackState).toBe("playing");
    expect(hLate.controller.player.resampler.hasStarted).toBe(true);

    const sentBeforeLate = ws2.sent.length;
    ws2.serverJson("response.interrupted", { cancelled_generation_id: 1, active_generation_id: 2 });
    expect(hLate.controller.player.queue.minAcceptedGenerationId).toBe(2);
    expect(hLate.controller.state.uiState).toBe("speaking");
    expect(hLate.controller.player.playbackState).toBe("playing");
    expect(hLate.controller.player.resampler.hasStarted).toBe(true);
    const lateStoppedAcks = ws2.sent
      .slice(sentBeforeLate)
      .filter((x) => typeof x === "string" && x.includes("playback_stopped"));
    expect(lateStoppedAcks).toHaveLength(0);
    // Worklet continues rendering Turn 2 cleanly
    hLate.renderPlayback(4);
    expect(hLate.controller.player.playbackNode.engine.activeGenerationId).toBe(3);
    expect(hLate.controller.player.playbackNode.engine.minAcceptedGenerationId).toBe(2);
  });
});
