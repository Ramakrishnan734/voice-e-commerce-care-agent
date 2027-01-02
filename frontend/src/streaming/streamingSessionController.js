/**
 * Pure-JS streaming voice session coordinator wiring WsVoiceClient,
 * StreamingAudioPlayer, REST session/OTP endpoints, M25 double fencing,
 * rAF-batched token rendering, single-call OTP derivation, and goodbye drain.
 *
 * Fully testable in Node Vitest without React or DOM globals.
 */

import {
  checkHealth,
  endSession,
  resendOtp,
  startSession,
  verifyOtp,
} from "../api/voiceApi.js";
import { StreamingAudioPlayer } from "../audio/streamingAudioPlayer.js";
import { LatencyTracker } from "../observability/latencyTracker.js";
import { INITIAL_OTP_UI_STATE, deriveOtpUiState } from "../utils/otpHelpers.js";
import {
  INITIAL_SUPPORT_CONTEXT,
  classifyMessageCategory,
  extractSupportContext,
  formatTimestamp,
} from "../utils/sessionContext.js";
import { FLAG_FIRST_AUDIO_CHUNK } from "./protocol.js";
import { WsVoiceClient } from "./wsVoiceClient.js";

export const GOODBYE_DRAIN_FALLBACK_MS = 12000;
export const STOP_DEBOUNCE_MS = 200;
const MAX_FLUSH_REASONS = 32;

export function createInitialStreamingState() {
  return {
    sessionId: null,
    uiState: "idle",
    wsState: "idle",
    healthStatus: "checking",
    messages: [],
    interimTranscript: "",
    supportContext: INITIAL_SUPPORT_CONTEXT,
    otpState: INITIAL_OTP_UI_STATE,
    devMockOtp: null,
    isOtpSubmitting: false,
    isMicActive: false,
    isAudioSuspended: false,
    errorMessage: "",
    warningMessage: "",
    lastLatency: null,
    latencySnapshot: null,
    capabilities: null,
  };
}

export class StreamingSessionController {
  constructor(options = {}) {
    this.api = {
      checkHealth: options.api?.checkHealth ?? checkHealth,
      startSession: options.api?.startSession ?? startSession,
      verifyOtp: options.api?.verifyOtp ?? verifyOtp,
      resendOtp: options.api?.resendOtp ?? resendOtp,
      endSession: options.api?.endSession ?? endSession,
    };
    this.nowFn =
      options.nowFn ??
      (() => (typeof globalThis.performance !== "undefined" ? globalThis.performance.now() : Date.now()));
    this.setTimeoutFn = options.setTimeoutFn ?? ((fn, ms) => globalThis.setTimeout(fn, ms));
    this.clearTimeoutFn = options.clearTimeoutFn ?? ((id) => globalThis.clearTimeout(id));
    this.rafFn =
      options.rafFn ??
      (typeof globalThis.requestAnimationFrame === "function"
        ? (cb) => globalThis.requestAnimationFrame(cb)
        : (cb) => this.setTimeoutFn(cb, 0));
    this.cancelRafFn =
      options.cancelRafFn ??
      (typeof globalThis.cancelAnimationFrame === "function"
        ? (id) => globalThis.cancelAnimationFrame(id)
        : (id) => this.clearTimeoutFn(id));

    this.state = createInitialStreamingState();
    this.listeners = new Set();

    this.disposed = false;
    this.callToken = 0;
    this.abortController = null;

    this.activeGenerationId = 0;
    this.activeTurnId = null;
    this.lastStopSentAt = -STOP_DEBOUNCE_MS;
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
    this._micToggleSeq = 0;
    this.goodbyeTimer = null;
    this.hasActiveAudioForGen = new Set();

    this.pendingAgentResultByGen = new Map();
    this.ttsMetadataByGen = new Map();
    // Backend M24 emits no wire signal on tts_audio_start_rejected, so no separate set is tracked.
    this.streamBuffersByGen = new Map();
    // M27-ARCH-R3-M1: FIFO-capped per-gen flush reasons; NOT pruned inside _evictPerGenMaps().
    this._flushReasonByGen = new Map();
    this.pendingTokenRaf = null;
    this.dirtyTokenGens = new Set();

    this.latencyTracker =
      options.latencyTracker ??
      new LatencyTracker({
        nowFn: this.nowFn,
        wallNowFn: options.wallNowFn,
      });

    this.player =
      options.player ??
      new StreamingAudioPlayer({
        setTimeoutFn: this.setTimeoutFn,
        clearTimeoutFn: this.clearTimeoutFn,
        ...options.playerOptions,
        onFirstAudioPlayed: (msg) => this._handleFirstAudioPlayed(msg),
        onPlaybackFlushed: (msg) => this._handlePlaybackFlushed(msg),
        onPlaybackDrained: (msg) => this._handlePlaybackDrained(msg),
        onEosNoop: (msg) => this._handleEosNoop(msg),
        onAudioStateChange: (audioState) => this._handleAudioStateChange(audioState),
        onCaptureFrame: (buf) => this._handleCaptureFrame(buf),
        onCaptureEnded: () => this._handleCaptureEnded(),
        onAudioError: (err) => this._handleAudioError(err),
        onTruncation: (info) => this._handleTruncation(info),
        onMp3Finished: (info) => this._handleMp3Finished(info),
      });

    this.wsClient =
      options.wsClient ??
      new WsVoiceClient({
        ...options.wsOptions,
        onEpochChange: (epoch, meta) => this._handleEpochChange(epoch, meta),
        onSocketOpen: ({ epoch }) =>
          this.latencyTracker.recordSessionEvent("ws.open", {
            connectionEpoch: epoch,
            component: "frontend_ws",
            stage: "ws_connect",
            source: "local_hook",
          }),
        onSessionStartSent: ({ epoch }) =>
          this.latencyTracker.recordSessionEvent("ws.session_start_sent", {
            connectionEpoch: epoch,
            component: "frontend_ws",
            stage: "ws_connect",
            source: "local_hook",
          }),
        onHeartbeatPong: (cal) => this.latencyTracker.recordHeartbeatPong(cal),
        onTransientClose: ({ epoch, code }) => {
          this.latencyTracker.clearCalibration();
          this.latencyTracker.recordSessionEvent("ws.close", {
            connectionEpoch: epoch,
            component: "frontend_ws",
            stage: "ws_connect",
            source: "local_hook",
            metadata: { close_code: code, is_reconnect: true },
          });
        },
        onReconnectScheduled: ({ epoch, attempt, delayMs, code }) =>
          this.latencyTracker.recordSessionEvent("ws.reconnect_scheduled", {
            connectionEpoch: epoch,
            component: "frontend_ws",
            stage: "ws_connect",
            source: "local_hook",
            metadata: { attempt, delay_ms: delayMs, close_code: code, is_reconnect: true },
          }),
        onSessionReady: (env, epoch) => this._handleSessionReady(env, epoch),
        onControlEvent: (env, epoch) => this._handleControlEvent(env, epoch),
        onBinaryFrame: (frame, epoch) => this._handleBinaryFrame(frame, epoch),
        onStateChange: (wsState) => this._patchState({ wsState }),
        onClose: (info) => this._handleWsClose(info),
        onProtocolError: (err) => this._handleProtocolError(err),
      });
  }

  _setFlushReason(generationId, reason) {
    if (!Number.isInteger(generationId) || generationId <= 0 || !reason) return;
    if (this._flushReasonByGen.has(generationId)) {
      this._flushReasonByGen.delete(generationId);
    }
    this._flushReasonByGen.set(generationId, reason);
    while (this._flushReasonByGen.size > MAX_FLUSH_REASONS) {
      const oldest = this._flushReasonByGen.keys().next().value;
      this._flushReasonByGen.delete(oldest);
    }
  }

  _latencyPatch() {
    return { latencySnapshot: this.latencyTracker.getSnapshot() };
  }

  subscribe(listener) {
    this.listeners.add(listener);
    listener(this.state);
    return () => this.listeners.delete(listener);
  }

  _patchState(patch) {
    if (this.disposed) return;
    this.state = {
      ...this.state,
      ...(typeof patch === "function" ? patch(this.state) : patch),
    };
    for (const listener of this.listeners) {
      listener(this.state);
    }
  }

  resetForMount() {
    this.disposed = false;
    this.micTogglePending = false;
    this.latencyTracker.resetForMount();
  }

  async refreshHealth() {
    const res = await this.api.checkHealth();
    if (!this.disposed) {
      this._patchState({ healthStatus: res?.ok ? "connected" : "offline" });
    }
    return Boolean(res?.ok);
  }

  _abortActiveRequest() {
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
  }

  _beginRequest() {
    this._abortActiveRequest();
    const controller = new AbortController();
    this.abortController = controller;
    return { token: this.callToken, signal: controller.signal };
  }

  _clearGoodbyeTimer() {
    if (this.goodbyeTimer !== null) {
      this.clearTimeoutFn(this.goodbyeTimer);
      this.goodbyeTimer = null;
    }
  }

  _clearPendingTokenRaf() {
    if (this.pendingTokenRaf !== null) {
      this.cancelRafFn(this.pendingTokenRaf);
      this.pendingTokenRaf = null;
    }
    this.dirtyTokenGens.clear();
  }

  _clearPerEpochMaps() {
    this._clearPendingTokenRaf();
    this.pendingAgentResultByGen.clear();
    this.ttsMetadataByGen.clear();
    this.streamBuffersByGen.clear();
    this.hasActiveAudioForGen.clear();
    this._flushReasonByGen.clear();
    this.activeGenerationId = 0;
    this.activeTurnId = null;
  }

  _evictPerGenMaps(minGen) {
    for (const genId of this.pendingAgentResultByGen.keys()) {
      if (genId < minGen) this.pendingAgentResultByGen.delete(genId);
    }
    for (const genId of this.ttsMetadataByGen.keys()) {
      if (genId < minGen) this.ttsMetadataByGen.delete(genId);
    }
    for (const genId of this.streamBuffersByGen.keys()) {
      if (genId < minGen) this.streamBuffersByGen.delete(genId);
    }
    for (const genId of this.hasActiveAudioForGen) {
      if (genId < minGen) this.hasActiveAudioForGen.delete(genId);
    }
    for (const genId of this.dirtyTokenGens) {
      if (genId < minGen) this.dirtyTokenGens.delete(genId);
    }
  }

  _isStaleGen(genId) {
    if (!Number.isInteger(genId) || genId <= 0) return true;
    return genId < this.player.queue.minAcceptedGenerationId;
  }

  _upsertAssistantMessage(genId, patch) {
    this._patchState((prev) => {
      const idx = prev.messages.findIndex(
        (msg) => msg.role === "assistant" && msg.generationId === genId
      );
      if (idx === -1) {
        return {
          messages: [
            ...prev.messages,
            {
              role: "assistant",
              generationId: genId,
              text: "",
              fallback: false,
              warning: "",
              timestamp: formatTimestamp(),
              ...patch,
            },
          ],
        };
      }
      const next = prev.messages.slice();
      next[idx] = { ...next[idx], ...patch };
      return { messages: next };
    });
  }

  _finishGoodbyeDrain() {
    this.callToken += 1;
    this._micToggleSeq += 1;
    this._abortActiveRequest();
    this._clearGoodbyeTimer();
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
    this.player.dispose();
    this._clearPerEpochMaps();
    this.latencyTracker.finalizeOpenTurns("goodbye");
    this._patchState((prev) => ({
      sessionId: null,
      isMicActive: false,
      isOtpSubmitting: false,
      isAudioSuspended: false,
      errorMessage: "",
      warningMessage: "",
      interimTranscript: "",
      otpState: INITIAL_OTP_UI_STATE,
      devMockOtp: null,
      uiState: "ended",
      ...this._latencyPatch(),
      messages: [
        ...prev.messages,
        { role: "system", text: "Call ended", timestamp: formatTimestamp() },
      ],
    }));
  }

  _cleanupOnFatalClose(errorMessage) {
    this.callToken += 1;
    this._micToggleSeq += 1;
    this._abortActiveRequest();
    this._clearGoodbyeTimer();
    this._clearPendingTokenRaf();
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
    this.player.dispose();
    this._clearPerEpochMaps();
    this.latencyTracker.finalizeOpenTurns("fatal_close");
    this._patchState({
      sessionId: null,
      isMicActive: false,
      isOtpSubmitting: false,
      isAudioSuspended: false,
      errorMessage,
      warningMessage: "",
      interimTranscript: "",
      otpState: INITIAL_OTP_UI_STATE,
      devMockOtp: null,
      uiState: "error",
      ...this._latencyPatch(),
    });
  }

  async startCall() {
    this.disposed = false;
    this.callToken += 1;
    this._micToggleSeq += 1;
    const { token, signal } = this._beginRequest();
    this._clearGoodbyeTimer();
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
    // Reset latency tracker BEFORE wsClient.close() and unlockOnUserGesture() so sync audio errors are retained.
    this.latencyTracker.resetForNewCall();
    this.latencyTracker.recordSessionEvent("session.start_requested", {
      component: "frontend_session",
      stage: "session_setup",
      source: "local_hook",
    });
    this.wsClient.close({ sendSessionEnd: false, suppressCallback: true });
    this.player.dispose();
    this.player.resetForNewCall();
    this._clearPerEpochMaps();

    // CRITICAL (§12): Create AudioContext and call resume() SYNCHRONOUSLY before ANY await.
    this.player.unlockOnUserGesture();

    this._patchState({
      errorMessage: "",
      warningMessage: "",
      interimTranscript: "",
      isOtpSubmitting: false,
      isMicActive: false,
    });

    let session;
    try {
      session = await this.api.startSession(undefined, { signal });
      if (this.abortController?.signal === signal) this.abortController = null;
      if (this.disposed || token !== this.callToken) return false;
    } catch (err) {
      if (this.abortController?.signal === signal) this.abortController = null;
      if (this.disposed || token !== this.callToken || err?.name === "AbortError") return false;
      this.latencyTracker.recordSessionEvent("session.create_failed", {
        component: "frontend_session",
        stage: "session_setup",
        source: "rest_api",
        metadata: { error_code: err?.status ? `http_${err.status}` : "session_create_failed" },
      });
      await this.refreshHealth();
      if (this.disposed || token !== this.callToken) return false;
      this.player.dispose();
      this._patchState({
        errorMessage: err?.message || "Could not start the call. Backend may be unavailable.",
        uiState: "error",
        ...this._latencyPatch(),
      });
      return false;
    }

    this.latencyTracker.setSessionId(session.session_id);
    this.latencyTracker.recordSessionEvent("session.created", {
      component: "frontend_session",
      stage: "session_setup",
      source: "rest_api",
    });

    this._patchState({
      sessionId: session.session_id,
      supportContext: INITIAL_SUPPORT_CONTEXT,
      otpState: INITIAL_OTP_UI_STATE,
      devMockOtp: null,
      messages: [{ role: "system", text: "Call started", timestamp: formatTimestamp() }],
      lastLatency: null,
      ...this._latencyPatch(),
      uiState: "idle",
    });

    this.refreshHealth().catch(() => {});
    this.player.initPlayback().catch(() => {});
    this.wsClient.connect(session.session_id);
    return true;
  }

  async endCall() {
    this.callToken += 1;
    this._micToggleSeq += 1;
    this._abortActiveRequest();
    this._clearGoodbyeTimer();
    this._clearPendingTokenRaf();
    const activeSessionId = this.state.sessionId;
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;

    this.wsClient.close({ sendSessionEnd: true, reason: "user_hangup" });
    this.player.dispose();
    this._clearPerEpochMaps();
    this.latencyTracker.finalizeOpenTurns("user_hangup");
    this.latencyTracker.recordSessionEvent("session.ended", {
      component: "frontend_session",
      stage: "session",
      source: "local_hook",
      metadata: { reason: "user_hangup" },
    });

    this._patchState((prev) => ({
      sessionId: null,
      isMicActive: false,
      isOtpSubmitting: false,
      isAudioSuspended: false,
      errorMessage: "",
      warningMessage: "",
      interimTranscript: "",
      otpState: INITIAL_OTP_UI_STATE,
      devMockOtp: null,
      uiState: "ended",
      ...this._latencyPatch(),
      messages: [
        ...prev.messages,
        { role: "system", text: "Call ended", timestamp: formatTimestamp() },
      ],
    }));

    if (activeSessionId) {
      try {
        await this.api.endSession(activeSessionId);
      } catch {
        /* best-effort cleanup */
      }
    }
  }

  async toggleMic() {
    if (this.disposed || !this.state.sessionId || this.drainingForClose) return false;
    if (this.micTogglePending) return this.state.isMicActive;
    const startCallToken = this.callToken;
    const toggleSeq = ++this._micToggleSeq;
    this.player.unlockOnUserGesture();
    this.micTogglePending = true;

    try {
      if (this.state.isMicActive) {
        this.latencyTracker.recordCaptureEvent("capture.start_flush");
        const acked = await this.player.flushCaptureAndWait("audio_input_end", 150, {
          disableAfterFlush: true,
        });
        if (
          this.disposed ||
          this.callToken !== startCallToken ||
          this._micToggleSeq !== toggleSeq
        ) {
          return false;
        }
        this.latencyTracker.recordCaptureEvent("capture.flush_completed", {
          metadata: { acked: Boolean(acked) },
        });
        if (!acked) {
          this.player.setCaptureEnabled(false);
        }
        if (this.disposed || !this.state.sessionId || this.drainingForClose || !this.state.isMicActive) {
          return false;
        }
        if (this.wsClient.sendAudioInputEnd("manual_stop")) {
          this.latencyTracker.recordCaptureEvent("capture.input_end_sent", {
            metadata: { reason: "manual_stop" },
          });
        }
        this._patchState({
          isMicActive: false,
          uiState: this.state.uiState === "listening" ? "processing" : this.state.uiState,
        });
        return false;
      }

      this.latencyTracker.recordCaptureEvent("capture.start_requested");
      const started = await this.player.startCapture();
      if (
        this.disposed ||
        this.callToken !== startCallToken ||
        this._micToggleSeq !== toggleSeq ||
        !this.state.sessionId ||
        this.drainingForClose
      ) {
        if (started && this.callToken === startCallToken) this.player.stopCapture();
        if (this.callToken === startCallToken) {
          this.latencyTracker.recordCaptureEvent("capture.cancelled", {
            metadata: { reason: "session_ended" },
          });
        }
        return false;
      }
      if (started) {
        this.latencyTracker.recordCaptureEvent("capture.ready");
        this._patchState({
          isMicActive: true,
          errorMessage: "",
          uiState: this.player.playbackState === "playing" ? "speaking" : "listening",
        });
      } else {
        this.latencyTracker.recordCaptureEvent("capture.cancelled", {
          metadata: { reason: "start_failed" },
        });
      }
      return started;
    } finally {
      if (this._micToggleSeq === toggleSeq) {
        this.micTogglePending = false;
      }
    }
  }

  cancelMicInput() {
    if (this.disposed || !this.state.isMicActive) return false;
    this.latencyTracker.recordCaptureEvent("capture.cancelled", {
      metadata: { reason: "cancel" },
    });
    this.player.flushCapture("cancel", { disableAfterFlush: true });
    this._patchState({
      isMicActive: false,
      interimTranscript: "",
      uiState: this.player.playbackState === "playing" ? "speaking" : "idle",
      ...this._latencyPatch(),
    });
    return true;
  }

  stopSpeaking() {
    if (this.disposed || !this.state.sessionId) return false;
    const now = this.nowFn();
    if (now - this.lastStopSentAt < STOP_DEBOUNCE_MS) return false;

    // Single optimistic fence per activeGenerationId prevents double-Stop leapfrog (§10.2).
    const cancelledGen = this.activeGenerationId;
    if (cancelledGen <= 0) {
      // M26-FA-L2: allow visible Stop button to stop active REST OTP AudioBufferSourceNode.
      if (this.player.hasActiveBufferSource) {
        this.lastStopSentAt = now;
        if (this.player.isRestOtpPlaying) {
          // Emit otp.audio_stopped BEFORE stopActiveBufferSource() and _finishGoodbyeDrain() (M27-ARCH-R3-L1).
          this.latencyTracker.closePlayingOtpStopped("user_stop");
        }
        this.player.stopActiveBufferSource();
        if (this.pendingSessionEndedClose && this.drainingForClose) {
          this._finishGoodbyeDrain();
        } else {
          this._patchState({
            uiState: this.state.isMicActive ? "listening" : "idle",
            ...this._latencyPatch(),
          });
        }
        return true;
      }
      return false;
    }
    this.lastStopSentAt = now;
    this.activeGenerationId = 0;
    const epoch = this.wsClient.connectionEpoch;
    this.latencyTracker.recordUserStop(cancelledGen, epoch);

    const wasPlayingRestOtp = this.player.isRestOtpPlaying;
    const preMp3BufferGen = this.player.activeBufferSourceGen;
    const flushResult = this.player.cancelAndFlush({
      cancelledGenerationId: cancelledGen,
      minAcceptedGenerationId: cancelledGen + 1,
      reason: "user_stop",
    });
    if (!flushResult.noop) {
      if (this.player.playbackNode) {
        this._setFlushReason(cancelledGen, "user_stop");
      }
      if (wasPlayingRestOtp && !this.player.isRestOtpPlaying) {
        this.latencyTracker.closePlayingOtpStopped("user_stop");
      }
      if (preMp3BufferGen === cancelledGen && !this.player.playbackNode) {
        this.latencyTracker.recordPlaybackEvent("playback.stopped", cancelledGen, epoch, {
          source: "local_hook",
          metadata: { reason: "user_stop", note: "mp3_buffer_stopped_sync", ramp_completed: false },
        });
      }
    }
    this._evictPerGenMaps(cancelledGen + 1);
    this.wsClient.sendResponseCancel(cancelledGen, "user_stop");
    this._patchState({
      uiState: this.state.isMicActive ? "listening" : "idle",
      ...this._latencyPatch(),
    });
    return true;
  }

  async resumeAudio() {
    const ok = await this.player.resumeContext();
    if (ok && !this.disposed) {
      this._patchState({ isAudioSuspended: false });
    }
    return ok;
  }

  setDevMockOtp(code) {
    this._patchState({ devMockOtp: code });
  }

  tickOtpCooldown() {
    this._patchState((prev) =>
      prev.otpState.active && prev.otpState.cooldownSeconds > 0
        ? { otpState: { ...prev.otpState, cooldownSeconds: Math.max(0, prev.otpState.cooldownSeconds - 1) } }
        : prev
    );
  }

  clearError() {
    // M26-FA-L1: never leave a stale sessionId attached to a permanently closed WS.
    const staleClosedSession =
      Boolean(this.state.sessionId) && !this.wsClient.isOpen && this.state.wsState === "closed";
    this._patchState(
      staleClosedSession
        ? {
            sessionId: null,
            isMicActive: false,
            otpState: INITIAL_OTP_UI_STATE,
            devMockOtp: null,
            errorMessage: "",
            warningMessage: "",
            uiState: "idle",
          }
        : { errorMessage: "", warningMessage: "", uiState: "idle" }
    );
    this.refreshHealth().catch(() => {});
  }

  async _submitOtpAction(kind, otpCode) {
    if (!this.state.sessionId || this.state.isOtpSubmitting || this.disposed || this.drainingForClose) return;

    const cancelledGen = this.activeGenerationId;
    const minAcceptedBeforePost = cancelledGen > 0 ? cancelledGen + 1 : this.player.queue.minAcceptedGenerationId;
    if (cancelledGen > 0) {
      this.activeGenerationId = 0;
      const epoch = this.wsClient.connectionEpoch;
      const wasPlayingRestOtp = this.player.isRestOtpPlaying;
      const preMp3BufferGen = this.player.activeBufferSourceGen;
      const flushResult = this.player.cancelAndFlush({
        cancelledGenerationId: cancelledGen,
        minAcceptedGenerationId: minAcceptedBeforePost,
        reason: "otp_submit",
      });
      if (!flushResult.noop) {
        if (this.player.playbackNode) {
          this._setFlushReason(cancelledGen, "otp_submit");
        }
        if (wasPlayingRestOtp && !this.player.isRestOtpPlaying) {
          this.latencyTracker.closePlayingOtpStopped("otp_submit");
        }
        if (preMp3BufferGen === cancelledGen && !this.player.playbackNode) {
          this.latencyTracker.recordPlaybackEvent("playback.stopped", cancelledGen, epoch, {
            source: "local_hook",
            metadata: { reason: "otp_submit", note: "mp3_buffer_stopped_sync", ramp_completed: false },
          });
        }
      }
      this._evictPerGenMaps(minAcceptedBeforePost);
      this.wsClient.sendResponseCancel(cancelledGen, "otp_submit");
    }

    // M26-FA-H1: snapshot WS gen and non-OTP interrupt counter immediately before REST POST.
    const epochAtStart = this.player.connectionEpoch;
    const wsGenAtPost = this.player.lastActiveWsGenerationId;
    const interruptSeqAtPost = this.player.nonOtpInterruptSeq;
    const sessionId = this.state.sessionId;
    this.latencyTracker.recordOtpRequestStarted(kind);
    this._patchState({ errorMessage: "", isOtpSubmitting: true, uiState: "processing" });
    const { token, signal } = this._beginRequest();

    try {
      const turn =
        kind === "verify"
          ? await this.api.verifyOtp(sessionId, otpCode, undefined, { signal })
          : await this.api.resendOtp(sessionId, undefined, { signal });
      if (this.abortController?.signal === signal) this.abortController = null;
      if (this.disposed || token !== this.callToken || this.drainingForClose) return;

      this.latencyTracker.recordOtpResponseReceived(turn);

      const now = formatTimestamp();
      const category = classifyMessageCategory(turn);
      const nextOtp = deriveOtpUiState(this.state.otpState, turn, kind);
      const shouldClearMock =
        Boolean(turn.session_ended) ||
        turn.error?.code === "auth_locked" ||
        turn.structured_data?.locked === true ||
        !nextOtp.active ||
        nextOtp.isExpired;

      this._patchState((prev) => ({
        isOtpSubmitting: false,
        lastLatency: turn.latency_ms?.total_ms ?? prev.lastLatency,
        supportContext: extractSupportContext(prev.supportContext, turn),
        otpState: nextOtp,
        devMockOtp: shouldClearMock ? null : prev.devMockOtp,
        ...this._latencyPatch(),
        messages: [
          ...prev.messages,
          {
            role: "system",
            text:
              kind === "verify"
                ? "Verification code submitted"
                : "Requested new verification code",
            timestamp: now,
          },
          {
            role: "assistant",
            text: turn.response_text,
            fallback: Boolean(turn.tts_fallback),
            status: turn.status,
            category: category.key,
            categoryLabel: category.label,
            timestamp: now,
          },
        ],
      }));

      let playedRestAudio = false;
      if (turn.audio_base64 && !turn.tts_fallback) {
        playedRestAudio = await this.player.playBase64Audio(turn.audio_base64, {
          epoch: epochAtStart,
          wsGenAtPost,
          interruptSeqAtPost,
        });
        if (this.disposed || token !== this.callToken) return;
        if (playedRestAudio) {
          this.latencyTracker.recordOtpAudioPlayStarted();
        } else if (this.latencyTracker.inFlightOtpTurnKey) {
          this.latencyTracker.recordOtpAudioPlaySkipped("player_returned_false");
        }
      } else {
        this.latencyTracker.finalizeInFlightOtpWithoutAudio({
          ttsFallback: Boolean(turn.tts_fallback),
        });
      }

      if (this.disposed || token !== this.callToken) return;
      if (playedRestAudio) {
        this._patchState({ uiState: "speaking", ...this._latencyPatch() });
        if (turn.session_ended) {
          // Wait for REST lockout/goodbye audio to finish playing instead of cutting off (M26-AUD-M2).
          this.drainingForClose = true;
          this.pendingSessionEndedClose = true;
          this.player.stopCapture();
          this.wsClient.detachForGoodbyeDrain();
          this._clearGoodbyeTimer();
          this.goodbyeTimer = this.setTimeoutFn(() => {
            if (!this.disposed && this.pendingSessionEndedClose) {
              this._finishGoodbyeDrain();
            }
          }, GOODBYE_DRAIN_FALLBACK_MS);
        }
        return;
      }
      if (turn.session_ended) {
        this.wsClient.close({ sendSessionEnd: false, suppressCallback: true });
        this._finishGoodbyeDrain();
      } else {
        this._patchState({
          uiState: this.state.isMicActive ? "listening" : "idle",
          ...this._latencyPatch(),
        });
      }
    } catch (err) {
      if (this.abortController?.signal === signal) this.abortController = null;
      if (this.disposed || token !== this.callToken || err?.name === "AbortError") return;
      this.latencyTracker.recordOtpRequestFailed({
        httpStatus: typeof err?.status === "number" ? err.status : null,
        errorCode: err?.status === 404 ? "session_expired" : "request_failed",
      });
      if (err?.status === 404) {
        this.callToken += 1;
        this._micToggleSeq += 1;
        this._abortActiveRequest();
        this._clearGoodbyeTimer();
        this._clearPendingTokenRaf();
        this.drainingForClose = false;
        this.pendingSessionEndedClose = false;
        this.micTogglePending = false;
        this.wsClient.close({ sendSessionEnd: false, suppressCallback: true });
        this.player.dispose();
        this._clearPerEpochMaps();
        this.latencyTracker.finalizeOpenTurns("session_expired");
        this._patchState({
          sessionId: null,
          isMicActive: false,
          isAudioSuspended: false,
          isOtpSubmitting: false,
          otpState: INITIAL_OTP_UI_STATE,
          devMockOtp: null,
          errorMessage: "This call session has expired. Please start a new call.",
          uiState: "error",
          ...this._latencyPatch(),
        });
      } else {
        this.refreshHealth().catch(() => {});
        this._patchState({
          isOtpSubmitting: false,
          errorMessage: err?.message || "Could not process your request.",
          uiState: "error",
          ...this._latencyPatch(),
        });
      }
    }
  }

  verifyOtp(otpCode) {
    return this._submitOtpAction("verify", otpCode);
  }

  resendOtp() {
    return this._submitOtpAction("resend");
  }

  _handleEpochChange(epoch, meta) {
    this._clearPerEpochMaps();
    this.player.resetEpoch(epoch, 0);
    this.latencyTracker.onEpochChange(epoch, meta);
  }

  _handleSessionReady(env, epoch = this.wsClient.connectionEpoch) {
    const payload = env.payload || {};
    const initialGen =
      typeof payload.active_generation_id === "number" ? payload.active_generation_id : 0;
    this._clearPerEpochMaps();
    this.player.resetEpoch(epoch, initialGen);
    this.latencyTracker.recordSessionEvent("ws.session_ready", {
      connectionEpoch: epoch,
      backendMonotonicMs: env?.ts_ms ?? null,
      component: "backend_session",
      stage: "ws_connect",
      source: "ws_control",
      metadata: {
        tts_streaming: Boolean(payload.tts_streaming),
        vad_enabled: Boolean(payload.vad_enabled),
        barge_in_enabled: Boolean(payload.barge_in_enabled),
      },
    });
    this._patchState({
      capabilities: payload,
      warningMessage: "",
      uiState: this.state.isMicActive ? "listening" : "idle",
      ...this._latencyPatch(),
    });
  }

  _handleBinaryFrame(frame, epoch = this.wsClient.connectionEpoch) {
    if (this.disposed) return;
    const wasPlayingRestOtp = this.player.isRestOtpPlaying;
    const result = this.player.handleBinaryFrame(frame);
    // Check implicitAdvanceFrom BEFORE !result?.accepted (immediate overflow without EOS).
    if (result?.implicitAdvanceFrom != null && this.player.playbackNode) {
      this._setFlushReason(result.implicitAdvanceFrom, "implicit_advance");
    }
    if (wasPlayingRestOtp && !this.player.isRestOtpPlaying) {
      this.latencyTracker.closePlayingOtpStopped("preempted_by_ws");
    }
    if (!result?.accepted) return;
    if (frame.generationId >= this.player.queue.minAcceptedGenerationId) {
      if (!result.overflowed && frame.payload && frame.payload.byteLength > 0) {
        this.activeGenerationId = Math.max(this.activeGenerationId, frame.generationId);
        this.hasActiveAudioForGen.add(frame.generationId);
        this.latencyTracker.recordBinaryAudioChunk(frame, epoch, {
          flagFirstAudioChunk: Boolean(frame.flags & FLAG_FIRST_AUDIO_CHUNK),
        });
      }
    }
  }

  _scheduleTokenFlush(genId) {
    this.dirtyTokenGens.add(genId);
    if (this.pendingTokenRaf !== null) return;
    this.pendingTokenRaf = this.rafFn(() => {
      this.pendingTokenRaf = null;
      if (this.disposed) return;
      const gens = Array.from(this.dirtyTokenGens);
      this.dirtyTokenGens.clear();
      for (const id of gens) {
        if (this._isStaleGen(id)) continue;
        const text = this.streamBuffersByGen.get(id);
        if (typeof text === "string") {
          this._upsertAssistantMessage(id, { text });
        }
      }
    });
  }

  _handleControlEvent(env, epoch = this.wsClient.connectionEpoch) {
    if (this.disposed) return;
    const { type, generation_id: genId, payload = {} } = env;

    if (type === "response.interrupted") {
      const cancelledGen = payload.cancelled_generation_id;
      const activeGen = payload.active_generation_id;
      const wasPlayingRestOtp = this.player.isRestOtpPlaying;
      const preMp3BufferGen = this.player.activeBufferSourceGen;
      const reason = payload.reason || payload.trigger_source || "response_interrupted";
      const flushResult = this.player.cancelAndFlush({
        activeGenerationId: activeGen,
        cancelledGenerationId: cancelledGen,
        reason,
      });
      this._evictPerGenMaps(flushResult.minAcceptedGenerationId);
      if (this.activeGenerationId < flushResult.minAcceptedGenerationId) {
        this.activeGenerationId = 0;
      }
      this.latencyTracker.recordResponseInterrupted(env, epoch);
      if (flushResult.noop) {
        return;
      }
      if (this.player.playbackNode) {
        this._setFlushReason(cancelledGen, reason);
      }
      if (wasPlayingRestOtp && !this.player.isRestOtpPlaying) {
        this.latencyTracker.closePlayingOtpStopped(payload.reason || "response_interrupted");
      }
      if (
        Number.isInteger(cancelledGen) &&
        cancelledGen > 0 &&
        preMp3BufferGen === cancelledGen &&
        !this.player.playbackNode
      ) {
        this.latencyTracker.recordPlaybackEvent("playback.stopped", cancelledGen, epoch, {
          source: "local_hook",
          metadata: { reason, note: "mp3_buffer_stopped_sync", ramp_completed: false },
        });
      }
      this._patchState({
        uiState: this.state.isMicActive ? "listening" : "idle",
        ...this._latencyPatch(),
      });
      return;
    }

    if (type === "turn.superseded") {
      this.latencyTracker.recordTurnSuperseded(env, epoch);
      // Match strictly by discarded_turn_id (never envelope generation_id, §2.2).
      if (
        payload.discarded_turn_id &&
        this.activeTurnId &&
        payload.discarded_turn_id === this.activeTurnId &&
        this.activeGenerationId === 0
      ) {
        this.activeTurnId = null;
        this._patchState({
          uiState: this.state.isMicActive ? "listening" : "idle",
          ...this._latencyPatch(),
        });
      }
      return;
    }

    if (type === "vad.speech_start") {
      this.latencyTracker.recordVadEvent("vad.speech_start", env, epoch, {
        vadEnabled: Boolean(this.state.capabilities?.vad_enabled),
      });
      this._patchState({ uiState: "listening" });
      return;
    }

    if (type === "vad.speech_end") {
      this.activeTurnId = env.turn_id ?? this.activeTurnId;
      this.latencyTracker.recordVadEvent("vad.speech_end", env, epoch, {
        vadEnabled: Boolean(this.state.capabilities?.vad_enabled),
      });
      this._patchState({ uiState: "processing" });
      return;
    }

    if (type === "transcript.partial") {
      this.latencyTracker.recordSttEvent("partial", env, epoch, {
        vadEnabled: Boolean(this.state.capabilities?.vad_enabled),
      });
      this._patchState({ interimTranscript: payload.text || "" });
      return;
    }

    if (type === "transcript.final") {
      const text = payload.text || "";
      this.latencyTracker.recordSttEvent("final", env, epoch, {
        vadEnabled: Boolean(this.state.capabilities?.vad_enabled),
      });
      this._patchState((prev) => ({
        interimTranscript: "",
        messages: text
          ? [...prev.messages, { role: "user", text, timestamp: formatTimestamp() }]
          : prev.messages,
      }));
      return;
    }

    if (type === "session.error") {
      this.latencyTracker.recordSessionEvent("session.error", {
        connectionEpoch: epoch,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_session",
        stage: "error",
        source: "ws_control",
        turnId: env?.turn_id || null,
        metadata: {
          error_code: payload.code,
          recoverable: payload.recoverable,
          retryable: payload.retryable,
        },
      });
      if (payload.recoverable) {
        this._patchState({
          warningMessage: payload.message || payload.code || "Temporary streaming warning.",
          ...this._latencyPatch(),
        });
      } else {
        this._patchState({
          errorMessage: payload.message || payload.code || "Streaming session error.",
          uiState: "error",
          ...this._latencyPatch(),
        });
      }
      return;
    }

    if (type === "session.ended") {
      this.latencyTracker.recordSessionEvent("session.ended", {
        connectionEpoch: epoch,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_session",
        stage: "session",
        source: "ws_control",
        metadata: { reason: payload.reason },
      });
      this._handleSessionEnded();
      return;
    }

    // All turn/LLM/TTS response events are fenced on generation_id >= minAcceptedGenerationId.
    if (
      type === "turn.agent_result" ||
      type === "llm.response_start" ||
      type === "llm.token" ||
      type === "llm.response_end" ||
      type === "tts.audio_start" ||
      type === "tts.alignment" ||
      type === "tts.audio_end" ||
      type === "metrics.turn_waterfall"
    ) {
      if (this._isStaleGen(genId)) {
        this.latencyTracker.recordStaleIgnored();
        return;
      }
    }

    if (type === "metrics.turn_waterfall") {
      this.latencyTracker.recordServerWaterfall(env, epoch);
      return;
    }

    if (type === "turn.agent_result") {
      this.activeGenerationId = Math.max(this.activeGenerationId, genId);
      this.activeTurnId = env.turn_id ?? this.activeTurnId;
      this.latencyTracker.recordResponseEvent("turn.agent_result", env, epoch);
      // Store result for single deriveOtpUiState() call on llm.response_end (M26-R2-L2).
      this.pendingAgentResultByGen.set(genId, payload);
      const category = classifyMessageCategory(payload);
      this._patchState((prev) => ({
        supportContext: extractSupportContext(prev.supportContext, payload),
      }));
      this._upsertAssistantMessage(genId, {
        status: payload.status,
        category: category.key,
        categoryLabel: category.label,
      });
      if (payload.session_ended === true) {
        this.drainingForClose = true;
        this.wsClient.setDrainingForClose(true);
      }
      return;
    }

    if (type === "llm.response_start") {
      this.activeGenerationId = Math.max(this.activeGenerationId, genId);
      this.latencyTracker.recordResponseEvent("llm.response_start", env, epoch);
      this.streamBuffersByGen.set(genId, "");
      this._upsertAssistantMessage(genId, { text: "" });
      return;
    }

    if (type === "llm.token") {
      this.latencyTracker.recordResponseEvent("llm.first_token", env, epoch);
      const nextText = (this.streamBuffersByGen.get(genId) || "") + (payload.delta || "");
      this.streamBuffersByGen.set(genId, nextText);
      this._scheduleTokenFlush(genId);
      return;
    }

    if (type === "llm.response_end") {
      const fullText =
        typeof payload.full_text === "string"
          ? payload.full_text
          : this.streamBuffersByGen.get(genId) || "";
      this.streamBuffersByGen.delete(genId);
      this.dirtyTokenGens.delete(genId);

      this.latencyTracker.recordResponseEvent("llm.response_end", env, epoch, {
        ttsStreamingEnabled: Boolean(this.state.capabilities?.tts_streaming),
      });

      const pendingResult = this.pendingAgentResultByGen.get(genId) || {};
      this.pendingAgentResultByGen.delete(genId);
      const mergedTurn = { ...pendingResult, response_text: fullText };
      const nextOtp = deriveOtpUiState(this.state.otpState, mergedTurn, "voice");
      const shouldClearMock =
        Boolean(mergedTurn.session_ended) ||
        mergedTurn.error?.code === "auth_locked" ||
        mergedTurn.structured_data?.locked === true ||
        !nextOtp.active ||
        nextOtp.isExpired;

      this._upsertAssistantMessage(genId, { text: fullText });
      this._patchState((prev) => ({
        otpState: nextOtp,
        devMockOtp: shouldClearMock ? null : prev.devMockOtp,
        lastLatency:
          typeof payload.total_ms === "number" ? payload.total_ms : prev.lastLatency,
        ...this._latencyPatch(),
      }));

      const noWorkletAudio =
        !this.state.capabilities?.tts_streaming ||
        (!this.hasActiveAudioForGen.has(genId) && !this.ttsMetadataByGen.has(genId) && this.pendingSessionEndedClose);

      if (noWorkletAudio) {
        if (this.pendingSessionEndedClose && this.drainingForClose && !this.hasActiveAudioForGen.has(genId)) {
          this._finishGoodbyeDrain();
        } else if (!this.state.capabilities?.tts_streaming) {
          if (genId === this.activeGenerationId) this.activeGenerationId = 0;
          this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
        }
      }
      return;
    }

    if (type === "tts.audio_start") {
      this.ttsMetadataByGen.set(genId, payload);
      this.latencyTracker.recordResponseEvent("tts.audio_start", env, epoch);
      return;
    }

    if (type === "tts.audio_end") {
      const isFallback = Boolean(payload.tts_fallback);
      this.latencyTracker.recordResponseEvent("tts.audio_end", env, epoch);
      this._upsertAssistantMessage(genId, { fallback: isFallback });

      if (payload.finish_reason === "fallback") {
        this.hasActiveAudioForGen.delete(genId);
        if (genId === this.activeGenerationId) this.activeGenerationId = 0;
        if (this.pendingSessionEndedClose && this.drainingForClose) {
          this._finishGoodbyeDrain();
        } else {
          this._patchState({
            uiState: this.state.isMicActive ? "listening" : "idle",
            ...this._latencyPatch(),
          });
        }
        return;
      }

      if (payload.finish_reason === "truncated" || payload.finish_reason === "completed") {
        if (payload.chunks_sent === 0 && !this.hasActiveAudioForGen.has(genId)) {
          if (genId === this.activeGenerationId) this.activeGenerationId = 0;
          if (this.pendingSessionEndedClose && this.drainingForClose) {
            this._finishGoodbyeDrain();
          } else {
            this._patchState({
              uiState: this.state.isMicActive ? "listening" : "idle",
              ...this._latencyPatch(),
            });
          }
          return;
        }
        // Fallback EOS only if binary FLAG_EOS has not already been forwarded.
        this.player.enqueueFallbackEos(genId);
      }
      this._patchState(this._latencyPatch());
    }
  }

  _handleSessionEnded() {
    this.player.stopCapture();
    this.wsClient.detachForGoodbyeDrain();
    this._patchState({ isMicActive: false });

    if (this.drainingForClose) {
      this.pendingSessionEndedClose = true;
      const hasPendingAudio =
        this.hasActiveAudioForGen.size > 0 ||
        this.player.hasActiveBufferSource ||
        this.player.queue.queuedChunks > 0 ||
        this.player.queue.estimatedWorkletSamples > 0 ||
        this.player.mp3BufferByGen.size > 0;
      if (!hasPendingAudio) {
        this._finishGoodbyeDrain();
        return;
      }
      this._clearGoodbyeTimer();
      this.goodbyeTimer = this.setTimeoutFn(() => {
        if (!this.disposed && this.pendingSessionEndedClose) {
          this._finishGoodbyeDrain();
        }
      }, GOODBYE_DRAIN_FALLBACK_MS);
      return;
    }

    this._finishGoodbyeDrain();
  }

  _handleWsClose({ code, drainingForClose, fatalErrorCode, fatalErrorMessage }) {
    if (this.disposed) return;
    this.latencyTracker.recordSessionEvent("ws.close", {
      connectionEpoch: this.wsClient.connectionEpoch,
      component: "frontend_ws",
      stage: "session",
      source: "local_hook",
      metadata: {
        close_code: code,
        error_code: fatalErrorCode || undefined,
      },
    });
    // M26-FA-M3: fatal client protocol closes reuse code 1000 for WHATWG; never report them as goodbye.
    if (fatalErrorCode) {
      this._cleanupOnFatalClose(
        fatalErrorMessage || `Connection closed due to protocol error (${fatalErrorCode}).`
      );
      return;
    }
    if (drainingForClose && this.drainingForClose) {
      this._handleSessionEnded();
      return;
    }
    if (code === 1000) {
      this.player.stopCapture();
      this._patchState({ isMicActive: false });
      this._finishGoodbyeDrain();
      return;
    }
    // M26-FA-L1: clean up player, sessionId, and OTP state on unrecoverable WS close.
    this._cleanupOnFatalClose(`Connection closed unexpectedly (${code}).`);
  }

  _handleFirstAudioPlayed(msg) {
    if (this.disposed || this._isStaleGen(msg.generationId)) return;
    if (this.latencyTracker.playingOtpTurnKey && !this.player.isRestOtpPlaying) {
      this.latencyTracker.closePlayingOtpStopped("preempted_by_ws");
    }
    this.latencyTracker.recordPlaybackEvent(
      "playback.first_audio_played",
      msg.generationId,
      this.wsClient.connectionEpoch,
      {
        source: "audio_callback",
        metadata: { played_ms: 0 },
      }
    );
    this.wsClient.sendPlaybackAck("first_audio_played", msg.generationId, 0);
    this._patchState({ uiState: "speaking", ...this._latencyPatch() });
  }

  _handlePlaybackFlushed(msg) {
    if (this.disposed) return;
    const sr = this.player.audioContext?.sampleRate || 48000;
    const playedMs = Math.round(((msg.renderedSamples || 0) / sr) * 1000);
    const flushReason = this._flushReasonByGen.get(msg.cancelledGenerationId);
    this._flushReasonByGen.delete(msg.cancelledGenerationId);
    if (msg.cancelledGenerationId > 0) {
      this.wsClient.sendPlaybackAck("playback_stopped", msg.cancelledGenerationId, playedMs);
      this.latencyTracker.recordPlaybackEvent(
        "playback.stopped",
        msg.cancelledGenerationId,
        this.wsClient.connectionEpoch,
        {
          source: "audio_callback",
          metadata: {
            played_ms: playedMs,
            ramp_completed: Boolean(msg.rampCompleted),
            reason: flushReason,
          },
        }
      );
    }
    // M26-FA-M4: do not clobber newer processing or active audio UI state from a delayed flushed callback.
    if (
      this.state.uiState === "processing" ||
      this.activeGenerationId > 0 ||
      this.player.hasActiveBufferSource ||
      this.player.playbackState === "playing"
    ) {
      return;
    }
    this._patchState({
      uiState: this.state.isMicActive ? "listening" : "idle",
      ...this._latencyPatch(),
    });
  }

  _handlePlaybackDrained(msg) {
    if (this.disposed) return;
    const sr = this.player.audioContext?.sampleRate || 48000;
    const playedMs = Math.round(((msg.renderedSamples || 0) / sr) * 1000);
    this.hasActiveAudioForGen.delete(msg.generationId);
    if (msg.generationId === this.activeGenerationId) {
      this.activeGenerationId = 0;
    }
    this.latencyTracker.recordPlaybackEvent(
      "playback.ended",
      msg.generationId,
      this.wsClient.connectionEpoch,
      {
        source: "audio_callback",
        metadata: { played_ms: playedMs },
      }
    );
    if (!this.drainingForClose && this.wsClient.isOpen) {
      this.wsClient.sendPlaybackAck("playback_ended", msg.generationId, playedMs);
    }
    if (this.pendingSessionEndedClose && this.drainingForClose) {
      this._finishGoodbyeDrain();
    } else {
      this._patchState({
        uiState: this.state.isMicActive ? "listening" : "idle",
        ...this._latencyPatch(),
      });
    }
  }

  _handleEosNoop(msg) {
    if (this.disposed) return;
    // Do not tear down an active MP3 generation on spurious PCM worklet eos_noop (M26-AUD-H4).
    if (this.player.hasActiveMp3ForGen(msg.generationId)) return;
    this.hasActiveAudioForGen.delete(msg.generationId);
    if (msg.generationId === this.activeGenerationId) {
      this.activeGenerationId = 0;
    }
    this.latencyTracker.recordPlaybackEvent(
      "playback.eos_noop",
      msg.generationId,
      this.wsClient.connectionEpoch,
      { source: "audio_callback" }
    );
    if (this.pendingSessionEndedClose && this.drainingForClose) {
      this._finishGoodbyeDrain();
    } else {
      this._patchState({
        uiState: this.state.isMicActive ? "listening" : "idle",
        ...this._latencyPatch(),
      });
    }
  }

  _handleMp3Finished(info) {
    if (this.disposed) return;
    if (info?.isRestOtp) {
      this.latencyTracker.recordOtpMp3Finished(info, this.player.isRestOtpPlaying);
      if (this.pendingSessionEndedClose && this.drainingForClose) {
        this._finishGoodbyeDrain();
      } else {
        this._patchState({
          uiState: this.state.isMicActive ? "listening" : "idle",
          ...this._latencyPatch(),
        });
      }
      return;
    }
    if (!info?.played && this.latencyTracker.playingOtpTurnKey && !this.player.isRestOtpPlaying) {
      this.latencyTracker.closePlayingOtpStopped("preempted_by_ws");
    }
    this.hasActiveAudioForGen.delete(info.generationId);
    if (info.generationId === this.activeGenerationId) {
      this.activeGenerationId = 0;
    }
    this.latencyTracker.recordPlaybackEvent(
      "playback.mp3_finished",
      info.generationId,
      this.wsClient.connectionEpoch,
      {
        source: "audio_callback",
        metadata: {
          duration_ms: info.durationMs || 0,
          reason: info.played === false && !info.reason ? "start_failed" : info.reason,
        },
      }
    );
    if (info.played && !this.drainingForClose && this.wsClient.isOpen) {
      this.wsClient.sendPlaybackAck("playback_ended", info.generationId, info.durationMs || 0);
    }
    if (this.pendingSessionEndedClose && this.drainingForClose) {
      this._finishGoodbyeDrain();
    } else {
      this._patchState({
        uiState: this.state.isMicActive ? "listening" : "idle",
        ...this._latencyPatch(),
      });
    }
  }

  _handleAudioStateChange(audioState) {
    this._patchState({ isAudioSuspended: audioState === "suspended" });
  }

  _handleCaptureFrame(samplesBuffer) {
    if (this.disposed || !this.wsClient.isOpen || this.drainingForClose) return;
    this.latencyTracker.incrementUplinkFrame();
    this.wsClient.sendAudioChunk(samplesBuffer);
  }

  _handleCaptureEnded() {
    this.latencyTracker.recordCaptureEvent("capture.ended");
    this._patchState({
      isMicActive: false,
      warningMessage: "Microphone disconnected. Please reconnect and tap the mic again.",
      ...this._latencyPatch(),
    });
  }

  _handleAudioError(err) {
    const code = err?.code || "";
    this.latencyTracker.recordAudioError(code || "audio_error");
    if (
      code === "mp3_decode_failed" ||
      code === "processor_error" ||
      code === "worklet_load_failed" ||
      code === "capture_worklet_load_failed" ||
      code === "capture_processor_error"
    ) {
      this._patchState({ warningMessage: err.message, ...this._latencyPatch() });
      return;
    }
    this._patchState({
      errorMessage: err?.message || "Audio error occurred.",
      uiState: "error",
      ...this._latencyPatch(),
    });
  }

  _handleTruncation(info) {
    if (!info?.generationId) return;
    this.latencyTracker.recordTruncation(
      info.generationId,
      info.kind,
      this.wsClient.connectionEpoch
    );
    this._upsertAssistantMessage(info.generationId, {
      warning: "Audio response was truncated due to buffer limits.",
    });
  }

  _handleProtocolError(err) {
    this.latencyTracker.recordSessionEvent("ws.protocol_error", {
      connectionEpoch: this.wsClient.connectionEpoch,
      component: "frontend_ws",
      stage: "ws_protocol",
      source: "local_hook",
      metadata: { error_code: err?.code || "invalid_frame" },
    });
    this._patchState({
      warningMessage: `Protocol warning: ${err?.code || "invalid_frame"}`,
      ...this._latencyPatch(),
    });
  }

  getLatencyReport() {
    return this.latencyTracker.getReport();
  }

  getDiagnostics() {
    const snap = this.latencyTracker.getSnapshot();
    return {
      ...this.player.getDiagnostics(),
      rttMs: this.wsClient.rttMs,
      serverOffsetMs: this.wsClient.serverOffsetMs,
      invalidBinaryCount: this.wsClient.invalidBinaryCount,
      invalidJsonCount: this.wsClient.invalidJsonCount,
      drainingForClose: this.drainingForClose,
      latency: {
        turnCount: snap.turns.length,
        latestTurnKey: snap.latestTurn?.turnKey || null,
        latestOutcome: snap.latestTurn?.outcome || null,
        latestTtfaMs: snap.latestTurn?.milestones?.clientPerceivedTtfaMs?.valueMs ?? null,
        latestSttFinalMs:
          snap.latestTurn?.stages?.find((s) => s.id === "stt_final")?.durationMs ?? null,
        latestLlmTtftMs: snap.latestTurn?.milestones?.firstTokenMs?.valueMs ?? null,
        latestTtsTtfbMs:
          snap.latestTurn?.stages?.find((s) => s.id === "tts_ttfb")?.durationMs ?? null,
        staleEventsIgnored: snap.counters.staleEventsIgnored,
        evictedTurns: snap.counters.evictedTurns,
      },
    };
  }

  dispose() {
    this.disposed = true;
    this.callToken += 1;
    this._micToggleSeq += 1;
    this.micTogglePending = false;
    this._abortActiveRequest();
    this._clearGoodbyeTimer();
    this._clearPendingTokenRaf();
    // sendSessionEnd: false is intentional so React 18 StrictMode unmount/remount does not terminate Redis session; endCall() sends session.end explicitly.
    this.wsClient.close({ sendSessionEnd: false, suppressCallback: true });
    this.player.dispose();
    this._flushReasonByGen.clear();
    this._clearPerEpochMaps();
    this.latencyTracker.dispose();
    this.listeners.clear();
  }
}
