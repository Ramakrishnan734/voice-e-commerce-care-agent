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
import { INITIAL_OTP_UI_STATE, deriveOtpUiState } from "../utils/otpHelpers.js";
import {
  INITIAL_SUPPORT_CONTEXT,
  classifyMessageCategory,
  extractSupportContext,
  formatTimestamp,
} from "../utils/sessionContext.js";
import { WsVoiceClient } from "./wsVoiceClient.js";

export const GOODBYE_DRAIN_FALLBACK_MS = 12000;
export const STOP_DEBOUNCE_MS = 200;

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
    this.goodbyeTimer = null;
    this.hasActiveAudioForGen = new Set();

    this.pendingAgentResultByGen = new Map();
    this.ttsMetadataByGen = new Map();
    // Backend M24 emits no wire signal on tts_audio_start_rejected, so no separate set is tracked.
    this.streamBuffersByGen = new Map();
    this.pendingTokenRaf = null;
    this.dirtyTokenGens = new Set();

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
        onSessionReady: (env) => this._handleSessionReady(env),
        onControlEvent: (env) => this._handleControlEvent(env),
        onBinaryFrame: (frame) => this._handleBinaryFrame(frame),
        onStateChange: (wsState) => this._patchState({ wsState }),
        onClose: (info) => this._handleWsClose(info),
        onProtocolError: (err) => this._handleProtocolError(err),
      });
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
    this._clearGoodbyeTimer();
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
    this.player.dispose();
    this._clearPerEpochMaps();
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
      messages: [
        ...prev.messages,
        { role: "system", text: "Call ended", timestamp: formatTimestamp() },
      ],
    }));
  }

  _cleanupOnFatalClose(errorMessage) {
    this._clearGoodbyeTimer();
    this._clearPendingTokenRaf();
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
    this.player.dispose();
    this._clearPerEpochMaps();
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
    });
  }

  async startCall() {
    this.disposed = false;
    this.callToken += 1;
    const { token, signal } = this._beginRequest();
    this._clearGoodbyeTimer();
    this.drainingForClose = false;
    this.pendingSessionEndedClose = false;
    this.micTogglePending = false;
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
      await this.refreshHealth();
      if (this.disposed || token !== this.callToken) return false;
      this.player.dispose();
      this._patchState({
        errorMessage: err?.message || "Could not start the call. Backend may be unavailable.",
        uiState: "error",
      });
      return false;
    }

    this._patchState({
      sessionId: session.session_id,
      supportContext: INITIAL_SUPPORT_CONTEXT,
      otpState: INITIAL_OTP_UI_STATE,
      devMockOtp: null,
      messages: [{ role: "system", text: "Call started", timestamp: formatTimestamp() }],
      lastLatency: null,
      uiState: "idle",
    });

    this.refreshHealth().catch(() => {});
    this.player.initPlayback().catch(() => {});
    this.wsClient.connect(session.session_id);
    return true;
  }

  async endCall() {
    this.callToken += 1;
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
    this.player.unlockOnUserGesture();
    this.micTogglePending = true;

    try {
      if (this.state.isMicActive) {
        const acked = await this.player.flushCaptureAndWait("audio_input_end", 150, {
          disableAfterFlush: true,
        });
        if (!acked) {
          this.player.setCaptureEnabled(false);
        }
        if (this.disposed || !this.state.sessionId || this.drainingForClose || !this.state.isMicActive) {
          return false;
        }
        this.wsClient.sendAudioInputEnd("manual_stop");
        this._patchState({
          isMicActive: false,
          uiState: this.state.uiState === "listening" ? "processing" : this.state.uiState,
        });
        return false;
      }

      const started = await this.player.startCapture();
      if (this.disposed || !this.state.sessionId || this.drainingForClose) {
        if (started) this.player.stopCapture();
        return false;
      }
      if (started) {
        this._patchState({
          isMicActive: true,
          errorMessage: "",
          uiState: this.player.playbackState === "playing" ? "speaking" : "listening",
        });
      }
      return started;
    } finally {
      this.micTogglePending = false;
    }
  }

  cancelMicInput() {
    if (this.disposed || !this.state.isMicActive) return false;
    this.player.flushCapture("cancel", { disableAfterFlush: true });
    this._patchState({
      isMicActive: false,
      interimTranscript: "",
      uiState: this.player.playbackState === "playing" ? "speaking" : "idle",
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
        this.player.stopActiveBufferSource();
        if (this.pendingSessionEndedClose && this.drainingForClose) {
          this._finishGoodbyeDrain();
        } else {
          this._patchState({
            uiState: this.state.isMicActive ? "listening" : "idle",
          });
        }
        return true;
      }
      return false;
    }
    this.lastStopSentAt = now;
    this.activeGenerationId = 0;

    this.player.cancelAndFlush({
      cancelledGenerationId: cancelledGen,
      minAcceptedGenerationId: cancelledGen + 1,
      reason: "user_stop",
    });
    this._evictPerGenMaps(cancelledGen + 1);
    this.wsClient.sendResponseCancel(cancelledGen, "user_stop");
    this._patchState({
      uiState: this.state.isMicActive ? "listening" : "idle",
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
    if (!this.state.sessionId || this.state.isOtpSubmitting || this.disposed) return;

    const cancelledGen = this.activeGenerationId;
    const minAcceptedBeforePost = cancelledGen > 0 ? cancelledGen + 1 : this.player.queue.minAcceptedGenerationId;
    if (cancelledGen > 0) {
      this.activeGenerationId = 0;
      this.player.cancelAndFlush({
        cancelledGenerationId: cancelledGen,
        minAcceptedGenerationId: minAcceptedBeforePost,
        reason: "otp_submit",
      });
      this._evictPerGenMaps(minAcceptedBeforePost);
      this.wsClient.sendResponseCancel(cancelledGen, "otp_submit");
    }

    // M26-FA-H1: snapshot WS gen and non-OTP interrupt counter immediately before REST POST.
    const epochAtStart = this.player.connectionEpoch;
    const wsGenAtPost = this.player.lastActiveWsGenerationId;
    const interruptSeqAtPost = this.player.nonOtpInterruptSeq;
    const sessionId = this.state.sessionId;
    this._patchState({ errorMessage: "", isOtpSubmitting: true, uiState: "processing" });
    const { token, signal } = this._beginRequest();

    try {
      const turn =
        kind === "verify"
          ? await this.api.verifyOtp(sessionId, otpCode, undefined, { signal })
          : await this.api.resendOtp(sessionId, undefined, { signal });
      if (this.abortController?.signal === signal) this.abortController = null;
      if (this.disposed || token !== this.callToken) return;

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
      }

      if (this.disposed || token !== this.callToken) return;
      if (playedRestAudio) {
        this._patchState({ uiState: "speaking" });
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
        });
      }
    } catch (err) {
      if (this.abortController?.signal === signal) this.abortController = null;
      if (this.disposed || token !== this.callToken || err?.name === "AbortError") return;
      if (err?.status === 404) {
        this.wsClient.close({ sendSessionEnd: false, suppressCallback: true });
        this.player.dispose();
        this._patchState({
          sessionId: null,
          isMicActive: false,
          isOtpSubmitting: false,
          otpState: INITIAL_OTP_UI_STATE,
          devMockOtp: null,
          errorMessage: "This call session has expired. Please start a new call.",
          uiState: "error",
        });
      } else {
        this.refreshHealth().catch(() => {});
        this._patchState({
          isOtpSubmitting: false,
          errorMessage: err?.message || "Could not process your request.",
          uiState: "error",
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

  _handleEpochChange(epoch) {
    this._clearPerEpochMaps();
    this.player.resetEpoch(epoch, 0);
  }

  _handleSessionReady(env) {
    const payload = env.payload || {};
    const initialGen =
      typeof payload.active_generation_id === "number" ? payload.active_generation_id : 0;
    this._clearPerEpochMaps();
    this.player.resetEpoch(this.wsClient.connectionEpoch, initialGen);
    this._patchState({
      capabilities: payload,
      warningMessage: "",
      uiState: this.state.isMicActive ? "listening" : "idle",
    });
  }

  _handleBinaryFrame(frame) {
    if (this.disposed) return;
    const result = this.player.handleBinaryFrame(frame);
    if (!result?.accepted) return;
    if (frame.generationId >= this.player.queue.minAcceptedGenerationId) {
      if (!result.overflowed && frame.payload && frame.payload.byteLength > 0) {
        this.activeGenerationId = Math.max(this.activeGenerationId, frame.generationId);
        this.hasActiveAudioForGen.add(frame.generationId);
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

  _handleControlEvent(env) {
    if (this.disposed) return;
    const { type, generation_id: genId, payload = {} } = env;

    if (type === "response.interrupted") {
      const cancelledGen = payload.cancelled_generation_id;
      const activeGen = payload.active_generation_id;
      const flushResult = this.player.cancelAndFlush({
        activeGenerationId: activeGen,
        cancelledGenerationId: cancelledGen,
        reason: payload.reason || payload.trigger_source || "response_interrupted",
      });
      this._evictPerGenMaps(flushResult.minAcceptedGenerationId);
      if (this.activeGenerationId < flushResult.minAcceptedGenerationId) {
        this.activeGenerationId = 0;
      }
      if (flushResult.noop) {
        return;
      }
      this._patchState({
        uiState: this.state.isMicActive ? "listening" : "idle",
      });
      return;
    }

    if (type === "turn.superseded") {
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
        });
      }
      return;
    }

    if (type === "vad.speech_start") {
      this._patchState({ uiState: "listening" });
      return;
    }

    if (type === "vad.speech_end") {
      this.activeTurnId = env.turn_id ?? this.activeTurnId;
      this._patchState({ uiState: "processing" });
      return;
    }

    if (type === "transcript.partial") {
      this._patchState({ interimTranscript: payload.text || "" });
      return;
    }

    if (type === "transcript.final") {
      const text = payload.text || "";
      this._patchState((prev) => ({
        interimTranscript: "",
        messages: text
          ? [...prev.messages, { role: "user", text, timestamp: formatTimestamp() }]
          : prev.messages,
      }));
      return;
    }

    if (type === "session.error") {
      if (payload.recoverable) {
        this._patchState({
          warningMessage: payload.message || payload.code || "Temporary streaming warning.",
        });
      } else {
        this._patchState({
          errorMessage: payload.message || payload.code || "Streaming session error.",
          uiState: "error",
        });
      }
      return;
    }

    if (type === "session.ended") {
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
      type === "tts.audio_end"
    ) {
      if (this._isStaleGen(genId)) return;
    }

    if (type === "turn.agent_result") {
      this.activeGenerationId = Math.max(this.activeGenerationId, genId);
      this.activeTurnId = env.turn_id ?? this.activeTurnId;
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
      this.streamBuffersByGen.set(genId, "");
      this._upsertAssistantMessage(genId, { text: "" });
      return;
    }

    if (type === "llm.token") {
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
      return;
    }

    if (type === "tts.audio_end") {
      const isFallback = Boolean(payload.tts_fallback);
      this._upsertAssistantMessage(genId, { fallback: isFallback });

      if (payload.finish_reason === "fallback") {
        this.hasActiveAudioForGen.delete(genId);
        if (genId === this.activeGenerationId) this.activeGenerationId = 0;
        if (this.pendingSessionEndedClose && this.drainingForClose) {
          this._finishGoodbyeDrain();
        } else {
          this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
        }
        return;
      }

      if (payload.finish_reason === "truncated" || payload.finish_reason === "completed") {
        if (payload.chunks_sent === 0 && !this.hasActiveAudioForGen.has(genId)) {
          if (genId === this.activeGenerationId) this.activeGenerationId = 0;
          if (this.pendingSessionEndedClose && this.drainingForClose) {
            this._finishGoodbyeDrain();
          } else {
            this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
          }
          return;
        }
        // Fallback EOS only if binary FLAG_EOS has not already been forwarded.
        this.player.enqueueFallbackEos(genId);
      }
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
    this.wsClient.sendPlaybackAck("first_audio_played", msg.generationId, 0);
    this._patchState({ uiState: "speaking" });
  }

  _handlePlaybackFlushed(msg) {
    if (this.disposed) return;
    const sr = this.player.audioContext?.sampleRate || 48000;
    const playedMs = Math.round(((msg.renderedSamples || 0) / sr) * 1000);
    if (msg.cancelledGenerationId > 0) {
      this.wsClient.sendPlaybackAck("playback_stopped", msg.cancelledGenerationId, playedMs);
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
    this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
  }

  _handlePlaybackDrained(msg) {
    if (this.disposed) return;
    const sr = this.player.audioContext?.sampleRate || 48000;
    const playedMs = Math.round(((msg.renderedSamples || 0) / sr) * 1000);
    this.hasActiveAudioForGen.delete(msg.generationId);
    if (msg.generationId === this.activeGenerationId) {
      this.activeGenerationId = 0;
    }
    if (!this.drainingForClose && this.wsClient.isOpen) {
      this.wsClient.sendPlaybackAck("playback_ended", msg.generationId, playedMs);
    }
    if (this.pendingSessionEndedClose && this.drainingForClose) {
      this._finishGoodbyeDrain();
    } else {
      this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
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
    if (this.pendingSessionEndedClose && this.drainingForClose) {
      this._finishGoodbyeDrain();
    } else {
      this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
    }
  }

  _handleMp3Finished(info) {
    if (this.disposed) return;
    if (info?.isRestOtp) {
      if (this.pendingSessionEndedClose && this.drainingForClose) {
        this._finishGoodbyeDrain();
      } else {
        this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
      }
      return;
    }
    this.hasActiveAudioForGen.delete(info.generationId);
    if (info.generationId === this.activeGenerationId) {
      this.activeGenerationId = 0;
    }
    if (info.played && !this.drainingForClose && this.wsClient.isOpen) {
      this.wsClient.sendPlaybackAck("playback_ended", info.generationId, info.durationMs || 0);
    }
    if (this.pendingSessionEndedClose && this.drainingForClose) {
      this._finishGoodbyeDrain();
    } else {
      this._patchState({ uiState: this.state.isMicActive ? "listening" : "idle" });
    }
  }

  _handleAudioStateChange(audioState) {
    this._patchState({ isAudioSuspended: audioState === "suspended" });
  }

  _handleCaptureFrame(samplesBuffer) {
    if (this.disposed || !this.wsClient.isOpen || this.drainingForClose) return;
    this.wsClient.sendAudioChunk(samplesBuffer);
  }

  _handleCaptureEnded() {
    this._patchState({
      isMicActive: false,
      warningMessage: "Microphone disconnected. Please reconnect and tap the mic again.",
    });
  }

  _handleAudioError(err) {
    const code = err?.code || "";
    if (
      code === "mp3_decode_failed" ||
      code === "processor_error" ||
      code === "worklet_load_failed" ||
      code === "capture_worklet_load_failed" ||
      code === "capture_processor_error"
    ) {
      this._patchState({ warningMessage: err.message });
      return;
    }
    this._patchState({
      errorMessage: err?.message || "Audio error occurred.",
      uiState: "error",
    });
  }

  _handleTruncation(info) {
    if (!info?.generationId) return;
    this._upsertAssistantMessage(info.generationId, {
      warning: "Audio response was truncated due to buffer limits.",
    });
  }

  _handleProtocolError(err) {
    this._patchState({
      warningMessage: `Protocol warning: ${err?.code || "invalid_frame"}`,
    });
  }

  getDiagnostics() {
    return {
      ...this.player.getDiagnostics(),
      rttMs: this.wsClient.rttMs,
      serverOffsetMs: this.wsClient.serverOffsetMs,
      invalidBinaryCount: this.wsClient.invalidBinaryCount,
      invalidJsonCount: this.wsClient.invalidJsonCount,
      drainingForClose: this.drainingForClose,
    };
  }

  dispose() {
    this.disposed = true;
    this.callToken += 1;
    this._abortActiveRequest();
    this._clearGoodbyeTimer();
    this._clearPendingTokenRaf();
    // sendSessionEnd: false is intentional so React 18 StrictMode unmount/remount does not terminate Redis session; endCall() sends session.end explicitly.
    this.wsClient.close({ sendSessionEnd: false, suppressCallback: true });
    this.player.dispose();
    this._clearPerEpochMaps();
    this.listeners.clear();
  }
}
