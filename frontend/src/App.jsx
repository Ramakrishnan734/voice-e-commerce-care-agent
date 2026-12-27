import { useCallback, useEffect, useRef, useState } from "react";
import {
  base64ToAudioUrl,
  checkHealth,
  endSession,
  fetchDevMockOtp,
  resendOtp,
  sendVoiceTurn,
  startSession,
  verifyOtp,
} from "./api/voiceApi.js";
import CallControls from "./components/CallControls.jsx";
import ConversationTranscript from "./components/ConversationTranscript.jsx";
import Header from "./components/Header.jsx";
import OtpVerificationCard from "./components/OtpVerificationCard.jsx";
import StreamingApp from "./components/StreamingApp.jsx";
import SupportContextStrip from "./components/SupportContextStrip.jsx";
import VoiceOrb from "./components/VoiceOrb.jsx";
import { useVoiceRecorder } from "./hooks/useVoiceRecorder.js";
import { isStreamingVoiceEnabled } from "./streaming/featureFlag.js";
import { INITIAL_OTP_UI_STATE, deriveOtpUiState } from "./utils/otpHelpers.js";
import {
  INITIAL_SUPPORT_CONTEXT,
  classifyMessageCategory,
  extractSupportContext,
  formatTimestamp,
} from "./utils/sessionContext.js";

function LegacyApp() {
  const [sessionId, setSessionId] = useState(null);
  const [uiState, setUiState] = useState("idle");
  const [healthStatus, setHealthStatus] = useState("checking");
  const [messages, setMessages] = useState([]);
  const [supportContext, setSupportContext] = useState(INITIAL_SUPPORT_CONTEXT);
  const [otpState, setOtpState] = useState(INITIAL_OTP_UI_STATE);
  const [devMockOtp, setDevMockOtp] = useState(null);
  const [isOtpSubmitting, setIsOtpSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");
  const [lastLatency, setLastLatency] = useState(null);
  const [audioLevel, setAudioLevel] = useState(0);

  const audioRef = useRef(null);
  const audioUrlRef = useRef(null);
  const audioCtxRef = useRef(null);
  const sourceNodeRef = useRef(null);
  const analyserNodeRef = useRef(null);
  const rafRef = useRef(null);
  const playbackResolverRef = useRef(null);
  const isMountedRef = useRef(true);
  const callTokenRef = useRef(0);
  const abortControllerRef = useRef(null);

  const {
    isRecording,
    isStarting,
    permissionError,
    start,
    stop,
    cancel,
    clearPermissionError,
  } = useVoiceRecorder();

  const abortActiveRequest = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
  }, []);

  const beginCallRequest = useCallback(() => {
    abortActiveRequest();
    const controller = new AbortController();
    abortControllerRef.current = controller;
    return { token: callTokenRef.current, signal: controller.signal };
  }, [abortActiveRequest]);

  const stopAudioAnalysis = useCallback(() => {
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    try {
      sourceNodeRef.current?.disconnect();
      analyserNodeRef.current?.disconnect();
    } catch {
      /* ignore already-disconnected nodes */
    }
    sourceNodeRef.current = null;
    analyserNodeRef.current = null;
    if (isMountedRef.current) setAudioLevel(0);
  }, []);

  const releaseAudioUrl = useCallback(() => {
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
  }, []);

  const stopPlayback = useCallback(
    (interrupted = true) => {
      const audio = audioRef.current;
      if (audio) {
        audio.onplaying = null;
        audio.onended = null;
        audio.onerror = null;
        audio.pause();
        audio.src = "";
        audioRef.current = null;
      }
      stopAudioAnalysis();
      releaseAudioUrl();
      if (playbackResolverRef.current) {
        const resolve = playbackResolverRef.current;
        playbackResolverRef.current = null;
        resolve({ interrupted });
      }
    },
    [releaseAudioUrl, stopAudioAnalysis]
  );

  const refreshHealth = useCallback(async () => {
    const res = await checkHealth();
    if (isMountedRef.current) {
      setHealthStatus(res.ok ? "connected" : "offline");
    }
    return res.ok;
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    refreshHealth();
    return () => {
      isMountedRef.current = false;
      callTokenRef.current += 1;
      abortActiveRequest();
      cancel();
      stopPlayback(true);
      if (audioCtxRef.current) {
        audioCtxRef.current.close().catch(() => {});
        audioCtxRef.current = null;
      }
    };
  }, [refreshHealth, abortActiveRequest, cancel, stopPlayback]);

  // Live 1-second resend cooldown timer while OTP keypad is active
  useEffect(() => {
    if (!otpState.active || otpState.cooldownSeconds <= 0) return undefined;
    const timer = window.setInterval(() => {
      setOtpState((prev) =>
        prev.active && prev.cooldownSeconds > 0
          ? { ...prev, cooldownSeconds: Math.max(0, prev.cooldownSeconds - 1) }
          : prev
      );
    }, 1000);
    return () => window.clearInterval(timer);
  }, [otpState.active, otpState.cooldownSeconds]);

  // Local development only: inspect active mock OTP when a new challenge is issued or rotated
  useEffect(() => {
    if (!import.meta.env.DEV) return undefined;
    if (!otpState.active || !sessionId || otpState.isExpired) {
      setDevMockOtp(null);
      return undefined;
    }
    let cancelled = false;
    fetchDevMockOtp(sessionId).then((code) => {
      if (!cancelled && isMountedRef.current) {
        setDevMockOtp(code);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [otpState.active, otpState.challengeNonce, otpState.isExpired, sessionId]);

  const startAudioAnalysis = useCallback((audio) => {
    try {
      const prefersReducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
      if (prefersReducedMotion) return;

      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;

      if (!audioCtxRef.current) {
        audioCtxRef.current = new AudioCtx();
      }
      const ctx = audioCtxRef.current;
      if (ctx.state === "suspended") {
        ctx.resume().catch(() => {});
      }

      const source = ctx.createMediaElementSource(audio);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 64;
      source.connect(analyser);
      analyser.connect(ctx.destination);
      sourceNodeRef.current = source;
      analyserNodeRef.current = analyser;

      const data = new Uint8Array(analyser.frequencyBinCount);
      const tick = () => {
        if (!analyserNodeRef.current || !isMountedRef.current) return;
        analyser.getByteFrequencyData(data);
        let sum = 0;
        for (let i = 0; i < data.length; i += 1) sum += data[i];
        const avg = data.length ? sum / (data.length * 255) : 0;
        setAudioLevel(Math.min(1, avg * 2.2));
        rafRef.current = requestAnimationFrame(tick);
      };
      rafRef.current = requestAnimationFrame(tick);
    } catch {
      /* Graceful fallback: CSS speaking animation runs without Web Audio analyser */
    }
  }, []);

  const playResponse = useCallback(
    (turn) => {
      if (!turn.audio_base64 || turn.tts_fallback) {
        return Promise.resolve({ interrupted: false });
      }
      stopPlayback(true);

      audioUrlRef.current = base64ToAudioUrl(turn.audio_base64, turn.audio_mime_type);
      const audio = new Audio(audioUrlRef.current);
      audioRef.current = audio;

      return new Promise((resolve) => {
        playbackResolverRef.current = resolve;

        const finish = (interrupted = false) => {
          if (audioRef.current !== audio && playbackResolverRef.current !== resolve) return;
          audio.onplaying = null;
          audio.onended = null;
          audio.onerror = null;
          if (audioRef.current === audio) audioRef.current = null;
          stopAudioAnalysis();
          releaseAudioUrl();
          if (playbackResolverRef.current === resolve) {
            playbackResolverRef.current = null;
            resolve({ interrupted });
          }
        };

        audio.onplaying = () => {
          if (isMountedRef.current) setUiState("speaking");
          startAudioAnalysis(audio);
        };
        audio.onended = () => finish(false);
        audio.onerror = () => finish(false);
        audio.play().catch(() => finish(false));
      });
    },
    [releaseAudioUrl, startAudioAnalysis, stopAudioAnalysis, stopPlayback]
  );

  const applyTurnOutcome = useCallback(
    async (
      turn,
      { source = "voice", systemEntryText = "", expectedToken = callTokenRef.current } = {}
    ) => {
      if (!isMountedRef.current || expectedToken !== callTokenRef.current) return;

      const now = formatTimestamp();
      const category = classifyMessageCategory(turn);

      setLastLatency(turn.latency_ms?.total_ms ?? null);
      setSupportContext((prev) => extractSupportContext(prev, turn));
      setOtpState((prev) => deriveOtpUiState(prev, turn, source));
      setMessages((prev) => [
        ...prev,
        ...(systemEntryText
          ? [{ role: "system", text: systemEntryText, timestamp: now }]
          : turn.transcript
            ? [{ role: "user", text: turn.transcript, timestamp: now }]
            : []),
        {
          role: "assistant",
          text: turn.response_text,
          fallback: turn.tts_fallback,
          status: turn.status,
          category: category.key,
          categoryLabel: category.label,
          timestamp: now,
        },
      ]);

      if (turn.audio_base64 && !turn.tts_fallback) {
        const playback = await playResponse(turn);
        if (!isMountedRef.current || playback?.interrupted || expectedToken !== callTokenRef.current) {
          return;
        }
      }

      if (turn.session_ended) {
        setSessionId(null);
        setOtpState(INITIAL_OTP_UI_STATE);
        setDevMockOtp(null);
        setMessages((prev) => [
          ...prev,
          { role: "system", text: "Call ended", timestamp: formatTimestamp() },
        ]);
        setUiState("ended");
      } else {
        setUiState("idle");
      }
    },
    [playResponse]
  );

  const handleTurnRequestError = useCallback(
    (err, expectedToken = callTokenRef.current) => {
      if (!isMountedRef.current || expectedToken !== callTokenRef.current || err?.name === "AbortError") {
        return;
      }
      if (err.status === 404) {
        setSessionId(null);
        setOtpState(INITIAL_OTP_UI_STATE);
        setDevMockOtp(null);
        setErrorMessage("This call session has expired. Please start a new call.");
        setUiState("error");
      } else {
        refreshHealth();
        setErrorMessage(err.message || "Could not process your request.");
        setUiState("error");
      }
    },
    [refreshHealth]
  );

  const handleStartCall = useCallback(async () => {
    callTokenRef.current += 1;
    const { token, signal } = beginCallRequest();
    cancel();
    stopPlayback(true);
    setIsOtpSubmitting(false);
    setErrorMessage("");
    clearPermissionError();
    try {
      const session = await startSession(fetch, { signal });
      if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
      if (!isMountedRef.current || token !== callTokenRef.current) return;
      setSessionId(session.session_id);
      refreshHealth();
      setSupportContext(INITIAL_SUPPORT_CONTEXT);
      setOtpState(INITIAL_OTP_UI_STATE);
      setDevMockOtp(null);
      setMessages([
        {
          role: "system",
          text: "Call started",
          timestamp: formatTimestamp(),
        },
      ]);
      setLastLatency(null);
      setUiState("idle");
    } catch (err) {
      if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
      if (!isMountedRef.current || token !== callTokenRef.current || err?.name === "AbortError") {
        return;
      }
      await refreshHealth();
      if (!isMountedRef.current || token !== callTokenRef.current) return;
      setErrorMessage(err.message || "Could not start the call. Backend may be unavailable.");
      setUiState("error");
    }
  }, [beginCallRequest, cancel, stopPlayback, clearPermissionError, refreshHealth]);

  const handleEndCall = useCallback(async () => {
    callTokenRef.current += 1;
    abortActiveRequest();
    cancel();
    stopPlayback(true);

    const activeSessionId = sessionId;
    setIsOtpSubmitting(false);
    setErrorMessage("");
    setSessionId(null);
    setOtpState(INITIAL_OTP_UI_STATE);
    setDevMockOtp(null);
    setMessages((prev) => [
      ...prev,
      { role: "system", text: "Call ended", timestamp: formatTimestamp() },
    ]);
    setUiState("ended");

    if (activeSessionId) {
      try {
        await endSession(activeSessionId);
      } catch {
        /* best-effort cleanup */
      }
    }
  }, [abortActiveRequest, cancel, stopPlayback, sessionId]);

  const handleCancelRecording = useCallback(() => {
    cancel();
    setErrorMessage("");
    setUiState("idle");
  }, [cancel]);

  useEffect(() => {
    if (!isRecording) return undefined;
    const onKeyDown = (event) => {
      if (event.key === "Escape") {
        handleCancelRecording();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isRecording, handleCancelRecording]);

  const handleRetry = useCallback(async () => {
    setErrorMessage("");
    clearPermissionError();
    await refreshHealth();
    setUiState("idle");
  }, [clearPermissionError, refreshHealth]);

  const handleMicClick = useCallback(async () => {
    if (
      uiState === "processing" ||
      uiState === "speaking" ||
      isOtpSubmitting ||
      isStarting ||
      !sessionId
    ) {
      return;
    }

    const activeToken = callTokenRef.current;

    if (!isRecording) {
      const started = await start();
      if (!isMountedRef.current || activeToken !== callTokenRef.current) {
        if (started === true) cancel();
        return;
      }
      if (started === true) {
        setErrorMessage("");
        setUiState("listening");
      } else if (started === false) {
        setUiState("error");
      }
      return;
    }

    const blob = await stop();
    if (!isMountedRef.current || activeToken !== callTokenRef.current) return;
    if (!blob || blob.size === 0) {
      setErrorMessage("No audio was captured. Please tap the mic and try speaking again.");
      setUiState("error");
      return;
    }

    setUiState("processing");
    const { token, signal } = beginCallRequest();
    try {
      const turn = await sendVoiceTurn(sessionId, blob, fetch, { signal });
      if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
      await applyTurnOutcome(turn, { source: "voice", expectedToken: token });
    } catch (err) {
      if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
      handleTurnRequestError(err, token);
    }
  }, [
    uiState,
    isOtpSubmitting,
    isStarting,
    sessionId,
    isRecording,
    start,
    stop,
    cancel,
    beginCallRequest,
    applyTurnOutcome,
    handleTurnRequestError,
  ]);

  const handleVerifyOtp = useCallback(
    async (otpCode) => {
      if (!sessionId || isOtpSubmitting) return;
      cancel();
      stopPlayback(true);
      setErrorMessage("");
      setIsOtpSubmitting(true);
      setUiState("processing");
      const { token, signal } = beginCallRequest();
      try {
        const turn = await verifyOtp(sessionId, otpCode, fetch, { signal });
        if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
        if (isMountedRef.current && token === callTokenRef.current) setIsOtpSubmitting(false);
        await applyTurnOutcome(turn, {
          source: "verify",
          systemEntryText: "Verification code submitted",
          expectedToken: token,
        });
      } catch (err) {
        if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
        if (isMountedRef.current && token === callTokenRef.current) setIsOtpSubmitting(false);
        handleTurnRequestError(err, token);
      }
    },
    [sessionId, isOtpSubmitting, cancel, stopPlayback, beginCallRequest, applyTurnOutcome, handleTurnRequestError]
  );

  const handleResendOtp = useCallback(async () => {
    if (!sessionId || isOtpSubmitting) return;
    cancel();
    stopPlayback(true);
    setErrorMessage("");
    setIsOtpSubmitting(true);
    setUiState("processing");
    const { token, signal } = beginCallRequest();
    try {
      const turn = await resendOtp(sessionId, fetch, { signal });
      if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
      if (isMountedRef.current && token === callTokenRef.current) setIsOtpSubmitting(false);
      await applyTurnOutcome(turn, {
        source: "resend",
        systemEntryText: "Requested new verification code",
        expectedToken: token,
      });
    } catch (err) {
      if (abortControllerRef.current?.signal === signal) abortControllerRef.current = null;
      if (isMountedRef.current && token === callTokenRef.current) setIsOtpSubmitting(false);
      handleTurnRequestError(err, token);
    }
  }, [sessionId, isOtpSubmitting, cancel, stopPlayback, beginCallRequest, applyTurnOutcome, handleTurnRequestError]);

  const activeError = errorMessage || permissionError || "";

  return (
    <div className="vc-shell">
      <Header healthStatus={healthStatus} callState={uiState} hasSession={Boolean(sessionId)} />

      <main className="vc-main">
        <div className="vc-voice-column">
          <VoiceOrb
            state={uiState}
            hasSession={Boolean(sessionId)}
            audioLevel={audioLevel}
            errorMessage={activeError}
            onRetry={handleRetry}
          />

          {Boolean(sessionId) && otpState.active && (
            <OtpVerificationCard
              otpState={otpState}
              devMockOtp={devMockOtp}
              isSubmitting={isOtpSubmitting}
              onVerify={handleVerifyOtp}
              onResend={handleResendOtp}
            />
          )}

          <CallControls
            hasSession={Boolean(sessionId)}
            isEnded={uiState === "ended"}
            isRecording={isRecording}
            isBusy={uiState === "processing" || uiState === "speaking" || isOtpSubmitting || isStarting}
            onStartCall={handleStartCall}
            onMicClick={handleMicClick}
            onCancelRecording={handleCancelRecording}
            onEndCall={handleEndCall}
          />

          <SupportContextStrip context={supportContext} />
        </div>

        <ConversationTranscript messages={messages} lastLatencyMs={lastLatency} />
      </main>
    </div>
  );
}

export default function App() {
  return isStreamingVoiceEnabled() ? <StreamingApp /> : <LegacyApp />;
}
