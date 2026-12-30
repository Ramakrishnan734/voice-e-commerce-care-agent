/**
 * VoiceCare v2.0 WebSocket client with hybrid binary + JSON framing,
 * heartbeat RTT/clock-offset tracking, epoch isolation, and bounded reconnect.
 */

import {
  CODEC_PCM_S16LE_16K,
  FRAME_UPLINK,
  MAX_BINARY_PAYLOAD_BYTES,
  MAX_JSON_MESSAGE_BYTES,
  NON_RECONNECTABLE_CLOSE_CODES,
  WS_CLOSE_NORMAL,
  buildJsonEnvelope,
  packBinaryFrame,
  resolveWebSocketUrl,
  unpackBinaryFrame,
  validateJsonEnvelope,
} from "./protocol.js";

const RECONNECT_DELAYS_MS = [500, 1000, 2000];
const HEARTBEAT_INTERVAL_MS = 15000;
const WS_OPEN = 1;
const UINT32_MOD = 0x100000000;
const UINT32_HALF = 0x80000000;
const MAX_HEARTBEAT_RTT_MS = 60000;

function signedMod32Delta(delta) {
  return ((((delta + UINT32_HALF) % UINT32_MOD) + UINT32_MOD) % UINT32_MOD) - UINT32_HALF;
}

export class WsVoiceClient {
  constructor(options = {}) {
    this.WebSocketCtor =
      options.WebSocketCtor ?? (typeof globalThis.WebSocket !== "undefined" ? globalThis.WebSocket : null);
    this.apiBase = options.apiBase;
    this.origin = options.origin;
    this.clientVersion = options.clientVersion ?? "voicecare-web-v2.0";
    this.responseMode = options.responseMode ?? "llm_stream";
    this.providerOverrides = options.providerOverrides ?? {};
    this.heartbeatIntervalMs = options.heartbeatIntervalMs ?? HEARTBEAT_INTERVAL_MS;
    this.reconnectDelaysMs = options.reconnectDelaysMs ?? RECONNECT_DELAYS_MS;

    this.nowFn =
      options.nowFn ??
      (() => (typeof globalThis.performance !== "undefined" ? globalThis.performance.now() : Date.now()));
    this.setIntervalFn = options.setIntervalFn ?? ((fn, ms) => globalThis.setInterval(fn, ms));
    this.clearIntervalFn = options.clearIntervalFn ?? ((id) => globalThis.clearInterval(id));
    this.setTimeoutFn = options.setTimeoutFn ?? ((fn, ms) => globalThis.setTimeout(fn, ms));
    this.clearTimeoutFn = options.clearTimeoutFn ?? ((id) => globalThis.clearTimeout(id));

    // Callbacks
    this.onEpochChange = options.onEpochChange ?? (() => {});
    this.onSessionReady = options.onSessionReady ?? (() => {});
    this.onControlEvent = options.onControlEvent ?? (() => {});
    this.onBinaryFrame = options.onBinaryFrame ?? (() => {});
    this.onStateChange = options.onStateChange ?? (() => {});
    this.onClose = options.onClose ?? (() => {});
    this.onProtocolError = options.onProtocolError ?? (() => {});
    this.onHeartbeatPong = options.onHeartbeatPong ?? (() => {});
    this.onSocketOpen = options.onSocketOpen ?? (() => {});
    this.onSessionStartSent = options.onSessionStartSent ?? (() => {});
    this.onReconnectScheduled = options.onReconnectScheduled ?? (() => {});
    this.onTransientClose = options.onTransientClose ?? (() => {});

    this.sessionId = null;
    this.ws = null;
    this.connectionEpoch = 0;
    this.connectPerfMs = 0;
    this.uplinkAudioSeq = 1;
    this.uplinkJsonSeq = 1;
    this.maxBinaryBytes = MAX_BINARY_PAYLOAD_BYTES;
    this.maxJsonBytes = MAX_JSON_MESSAGE_BYTES;

    this.didOpenOnce = false;
    this.didReceiveSessionReady = false;
    this.intentionalClose = false;
    this.drainingForClose = false;
    this.fatalProtocolErrorCode = null;
    this.fatalProtocolErrorMessage = "";
    this.reconnectAttempts = 0;
    this.reconnectTimer = null;
    this.heartbeatTimer = null;

    this.rttMs = null;
    this.serverOffsetMs = null;
    this.heartbeatEpoch = null;
    this.lastPongAtMs = null;
    this.anchorFeMs = null;
    this.anchorServerTsMs = null;
    this.invalidBinaryCount = 0;
    this.invalidJsonCount = 0;
  }

  get isOpen() {
    return Boolean(this.ws && this.ws.readyState === WS_OPEN);
  }

  relativeTsMs() {
    const raw = Math.floor(this.nowFn() - this.connectPerfMs);
    if (!Number.isFinite(raw) || raw < 0) return 0;
    return raw % 0x100000000;
  }

  setDrainingForClose(draining) {
    this.drainingForClose = Boolean(draining);
  }

  connect(sessionId) {
    if (!this.WebSocketCtor) {
      throw new Error("WebSocket API is unavailable in this environment.");
    }
    this.close({ sendSessionEnd: false, suppressCallback: true });

    this.sessionId = sessionId;
    this.intentionalClose = false;
    this.drainingForClose = false;
    this.didOpenOnce = false;
    this.didReceiveSessionReady = false;
    this.fatalProtocolErrorCode = null;
    this.fatalProtocolErrorMessage = "";
    this.reconnectAttempts = 0;
    this._openSocket({ isReconnect: false });
  }

  _clearHeartbeatCalibration(epoch = this.connectionEpoch) {
    this.rttMs = null;
    this.serverOffsetMs = null;
    this.heartbeatEpoch = epoch;
    this.lastPongAtMs = null;
    this.anchorFeMs = null;
    this.anchorServerTsMs = null;
  }

  _clearTimers() {
    if (this.heartbeatTimer !== null) {
      this.clearIntervalFn(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
    if (this.reconnectTimer !== null) {
      this.clearTimeoutFn(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  _detachSocket(ws) {
    if (!ws) return;
    ws.onopen = null;
    ws.onmessage = null;
    ws.onerror = null;
    ws.onclose = null;
  }

  _openSocket({ isReconnect }) {
    this._clearTimers();
    this.connectionEpoch += 1;
    const epoch = this.connectionEpoch;
    this._clearHeartbeatCalibration(epoch);
    this.connectPerfMs = this.nowFn();
    this.uplinkAudioSeq = 1;
    this.uplinkJsonSeq = 1;
    this.maxBinaryBytes = MAX_BINARY_PAYLOAD_BYTES;
    this.maxJsonBytes = MAX_JSON_MESSAGE_BYTES;

    this.onEpochChange(epoch, { isReconnect });
    this.onStateChange(isReconnect ? "reconnecting" : "connecting", epoch);

    let ws;
    try {
      const url = resolveWebSocketUrl(this.sessionId, {
        apiBase: this.apiBase,
        origin: this.origin,
      });
      ws = new this.WebSocketCtor(url);
      ws.binaryType = "arraybuffer";
    } catch (err) {
      // M26-FA-L6: handle synchronous WebSocket constructor / URL errors gracefully.
      this.ws = null;
      const message = err?.message || "Could not open streaming connection.";
      this.onStateChange("error", epoch);
      this.onStateChange("closed", epoch);
      this.onClose({
        code: 1006,
        reason: message,
        epoch,
        drainingForClose: this.drainingForClose,
        fatalErrorCode: "websocket_init_failed",
        fatalErrorMessage: message,
      });
      return;
    }
    this.ws = ws;

    ws.onopen = () => {
      if (this.ws !== ws || this.connectionEpoch !== epoch) return;
      this.didOpenOnce = true;
      // M26-FA-L6: do NOT reset reconnectAttempts here; wait until session.ready proves stability.
      this.connectPerfMs = this.nowFn();
      this.onSocketOpen({ epoch });
      this.onStateChange("open", epoch);
      this._sendSessionStart(epoch);
      this.heartbeatTimer = this.setIntervalFn(() => {
        if (this.ws === ws && this.isOpen) {
          this.sendControlEvent("ping", { client_ts_ms: this.relativeTsMs() });
        }
      }, this.heartbeatIntervalMs);
    };

    ws.onmessage = (event) => {
      if (this.ws !== ws || this.connectionEpoch !== epoch) return;
      this._handleMessage(event.data, epoch);
    };

    ws.onerror = () => {
      if (this.ws !== ws || this.connectionEpoch !== epoch) return;
      this.onStateChange("error", epoch);
    };

    ws.onclose = (event) => {
      if (this.ws !== ws || this.connectionEpoch !== epoch) return;
      this._clearTimers();
      this._detachSocket(ws);
      this._clearHeartbeatCalibration(epoch);
      this.ws = null;

      const code = typeof event?.code === "number" ? event.code : 1006;
      const reason = typeof event?.reason === "string" ? event.reason : "";

      const canReconnect =
        !this.intentionalClose &&
        !this.drainingForClose &&
        !NON_RECONNECTABLE_CLOSE_CODES.has(code) &&
        Boolean(this.sessionId);

      const maxAttempts = this.didOpenOnce ? this.reconnectDelaysMs.length : 1;
      if (canReconnect && this.reconnectAttempts < maxAttempts) {
        const delayMs = this.reconnectDelaysMs[this.reconnectAttempts] ?? 2000;
        this.reconnectAttempts += 1;
        this.onTransientClose({ epoch, code });
        this.onReconnectScheduled({ epoch, attempt: this.reconnectAttempts, delayMs, code });
        this.onStateChange("reconnecting", epoch);
        this.reconnectTimer = this.setTimeoutFn(() => {
          this.reconnectTimer = null;
          if (!this.intentionalClose && !this.drainingForClose && this.sessionId) {
            this._openSocket({ isReconnect: true });
          }
        }, delayMs);
        return;
      }

      this.onStateChange("closed", epoch);
      this.onClose({
        code,
        reason,
        epoch,
        drainingForClose: this.drainingForClose,
        fatalErrorCode: this.fatalProtocolErrorCode,
        fatalErrorMessage: this.fatalProtocolErrorMessage,
      });
    };
  }

  _sendSessionStart(epoch = this.connectionEpoch) {
    const payload = {
      client_version: this.clientVersion,
      response_mode: this.responseMode,
      audio: {
        sample_rate: 16000,
        channels: 1,
        encoding: "pcm_s16le",
        frame_ms: 32,
      },
    };
    // Omit optional provider fields unless explicitly user-configured (§2.2, M26-R1-L2).
    for (const key of ["stt_provider", "tts_provider", "tts_voice_id", "tts_codec"]) {
      const value = this.providerOverrides[key];
      if (typeof value === "string" && value.trim()) {
        payload[key] = value.trim();
      }
    }
    if (this.sendControlEvent("session.start", payload)) {
      this.onSessionStartSent({ epoch });
    }
  }

  _handleMessage(data, epoch) {
    if (typeof data === "string") {
      let envelope;
      try {
        envelope = validateJsonEnvelope(data, { maxBytes: this.maxJsonBytes });
      } catch (err) {
        this.invalidJsonCount += 1;
        this.onProtocolError({ code: err.code || "invalid_json", message: err.message });
        if (err.code === "unsupported_version" || err.code === "json_too_large") {
          this._closeForFatalProtocolError(err.code, err.message);
        }
        return;
      }

      if (envelope.type === "ping") {
        // Echo server_ts_ms as client_ts_ms so HeartbeatTracker measures matching clock origin.
        const serverTs = envelope.payload?.server_ts_ms;
        const echoTs =
          typeof serverTs === "number" && Number.isInteger(serverTs) && serverTs >= 0
            ? serverTs
            : this.relativeTsMs();
        this.sendControlEvent("pong", { client_ts_ms: echoTs });
        return;
      }

      if (envelope.type === "pong") {
        const sentTs = envelope.payload?.client_ts_ms;
        const serverTs = envelope.payload?.server_ts_ms;
        const validSent =
          typeof sentTs === "number" && Number.isInteger(sentTs) && sentTs >= 0 && sentTs < UINT32_MOD;
        const validServer =
          typeof serverTs === "number" &&
          Number.isInteger(serverTs) &&
          serverTs >= 0 &&
          serverTs < UINT32_MOD;

        if (!validSent || !validServer) {
          this._clearHeartbeatCalibration(epoch);
          return;
        }

        const receivedAtMs = this.nowFn();
        const elapsed = Math.floor(receivedAtMs - this.connectPerfMs);
        const nowRelTs = Number.isFinite(elapsed) && elapsed >= 0 ? elapsed % UINT32_MOD : 0;
        let rawRtt = nowRelTs - sentTs;
        if (rawRtt < -UINT32_HALF) rawRtt += UINT32_MOD;
        if (rawRtt < 0 || rawRtt > MAX_HEARTBEAT_RTT_MS) {
          this._clearHeartbeatCalibration(epoch);
          return;
        }

        const anchorFeMs = receivedAtMs - rawRtt / 2;
        const serverOffsetMs = signedMod32Delta(serverTs - (sentTs + rawRtt / 2));
        this.rttMs = rawRtt;
        this.serverOffsetMs = serverOffsetMs;
        this.heartbeatEpoch = epoch;
        this.lastPongAtMs = receivedAtMs;
        this.anchorFeMs = anchorFeMs;
        this.anchorServerTsMs = serverTs;
        this.onHeartbeatPong({
          epoch,
          rttMs: rawRtt,
          serverOffsetMs,
          anchorFeMs,
          anchorServerTsMs: serverTs,
          receivedAtMs,
        });
        return;
      }

      if (envelope.type === "session.ready") {
        this.didReceiveSessionReady = true;
        this.reconnectAttempts = 0;
        const payload = envelope.payload || {};
        if (typeof payload.max_binary_bytes === "number" && Number.isInteger(payload.max_binary_bytes) && payload.max_binary_bytes > 0) {
          this.maxBinaryBytes = Math.min(payload.max_binary_bytes, MAX_BINARY_PAYLOAD_BYTES);
        }
        if (typeof payload.max_json_bytes === "number" && Number.isInteger(payload.max_json_bytes) && payload.max_json_bytes > 0) {
          this.maxJsonBytes = Math.min(payload.max_json_bytes, MAX_JSON_MESSAGE_BYTES);
        }
        this.onSessionReady(envelope, epoch);
      }

      this.onControlEvent(envelope, epoch);
      return;
    }

    if (data instanceof ArrayBuffer || ArrayBuffer.isView(data)) {
      let frame;
      try {
        frame = unpackBinaryFrame(data, { maxPayloadBytes: this.maxBinaryBytes });
      } catch (err) {
        this.invalidBinaryCount += 1;
        this.onProtocolError({ code: err.code || "invalid_frame", message: err.message });
        if (err.code === "unsupported_version" || err.code === "payload_too_large") {
          this._closeForFatalProtocolError(err.code, err.message);
        }
        return;
      }
      this.onBinaryFrame(frame, epoch);
    }
  }

  _closeForFatalProtocolError(reasonCode, message = "") {
    // WHATWG WebSocket.close() only permits 1000 or 3000-4999 from browser clients (M26-AUD-H1).
    // Track fatal code/message separately so controller does not treat close(1000) as goodbye (M26-FA-M3).
    this.fatalProtocolErrorCode = reasonCode;
    this.fatalProtocolErrorMessage = message || `Protocol error (${reasonCode}).`;
    this.intentionalClose = true;
    try {
      this.ws?.close(WS_CLOSE_NORMAL, reasonCode);
    } catch {
      /* socket may already be closing or closed */
    }
  }

  sendControlEvent(eventType, payload = {}, { generationId = 0, turnId = null, responseId = null } = {}) {
    if (!this.isOpen || !this.sessionId) return false;
    const seq = this.uplinkJsonSeq;
    this.uplinkJsonSeq += 1;
    const raw = buildJsonEnvelope({
      eventType,
      sessionId: this.sessionId,
      seq,
      tsMs: this.relativeTsMs(),
      payload,
      generationId,
      turnId,
      responseId,
      maxBytes: this.maxJsonBytes,
    });
    this.ws.send(raw);
    return true;
  }

  sendAudioChunk(samplesBuffer, { flags = 0x00, codec = CODEC_PCM_S16LE_16K } = {}) {
    if (!this.isOpen) return false;
    const seq = this.uplinkAudioSeq;
    this.uplinkAudioSeq += 1;
    const frame = packBinaryFrame({
      frameType: FRAME_UPLINK,
      codec,
      generationId: 0,
      seq,
      tsMs: this.relativeTsMs(),
      payload: samplesBuffer,
      flags,
      maxPayloadBytes: this.maxBinaryBytes,
    });
    this.ws.send(frame.buffer.slice(frame.byteOffset, frame.byteOffset + frame.byteLength));
    return true;
  }

  sendAudioInputEnd(reason = "manual_stop") {
    return this.sendControlEvent("audio.input.end", { reason });
  }

  sendResponseCancel(targetGenerationId, reason = "user_stop") {
    if (!Number.isInteger(targetGenerationId) || targetGenerationId <= 0) {
      return false;
    }
    return this.sendControlEvent("response.cancel", {
      target_generation_id: targetGenerationId,
      reason,
    });
  }

  sendPlaybackAck(event, generationId, playedMs) {
    if (!this.isOpen) return false;
    const payload = {
      event,
      generation_id: generationId,
      client_ts_ms: this.relativeTsMs(),
    };
    if (typeof playedMs === "number" && Number.isFinite(playedMs) && playedMs >= 0) {
      payload.played_ms = Math.round(playedMs);
    }
    return this.sendControlEvent("metrics.playback_ack", payload, { generationId });
  }

  sendSessionConfig(payload) {
    return this.sendControlEvent("session.config", payload);
  }

  sendSessionEnd(reason = "user_hangup") {
    return this.sendControlEvent("session.end", { reason });
  }

  /**
   * Detach and close the WebSocket during goodbye drain while suppressing reconnect,
   * leaving playback AudioContext alive to finish draining queued audio (§11).
   */
  detachForGoodbyeDrain() {
    this.drainingForClose = true;
    this._clearTimers();
    this._clearHeartbeatCalibration();
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      this._detachSocket(ws);
      try {
        ws.close(WS_CLOSE_NORMAL, "goodbye_drain");
      } catch {
        /* already closed */
      }
    }
  }

  close({ sendSessionEnd = true, reason = "user_hangup", suppressCallback = false } = {}) {
    this.intentionalClose = true;
    this.fatalProtocolErrorCode = null;
    this.fatalProtocolErrorMessage = "";
    this._clearTimers();
    this._clearHeartbeatCalibration();
    const ws = this.ws;
    if (ws && sendSessionEnd && ws.readyState === WS_OPEN) {
      try {
        this.sendSessionEnd(reason);
      } catch {
        /* best effort */
      }
    }
    this.ws = null;
    if (ws) {
      this._detachSocket(ws);
      try {
        ws.close(WS_CLOSE_NORMAL, reason);
      } catch {
        /* ignore */
      }
    }
    if (!suppressCallback) {
      this.onStateChange("closed", this.connectionEpoch);
    }
  }
}
