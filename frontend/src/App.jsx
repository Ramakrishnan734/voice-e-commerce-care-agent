import { useCallback, useEffect, useRef, useState } from "react";
import {
  base64ToAudioUrl,
  checkHealth,
  endSession,
  sendVoiceTurn,
  startSession,
} from "./api/voiceApi.js";
import CallControls from "./components/CallControls.jsx";
import ConversationTranscript from "./components/ConversationTranscript.jsx";
import Header from "./components/Header.jsx";
import SupportContextStrip from "./components/SupportContextStrip.jsx";
import VoiceOrb from "./components/VoiceOrb.jsx";
import { useVoiceRecorder } from "./hooks/useVoiceRecorder.js";
import {
  INITIAL_SUPPORT_CONTEXT,
  classifyMessageCategory,
  extractSupportContext,
  formatTimestamp,
} from "./utils/sessionContext.js";

export default function App() {
  const [sessionId, setSessionId] = useState(null);
  const [uiState, setUiState] = useState("idle");
  const [healthStatus, setHealthStatus] = useState("checking");
  const [messages, setMessages] = useState([]);
  const [supportContext, setSupportContext] = useState(INITIAL_SUPPORT_CONTEXT);
  const [errorMessage, setErrorMessage] = useState("");
  const [lastLatency, setLastLatency] = useState(null);
  const [audioLevel, setAudioLevel] = useState(0);

  const audioRef = useRef(null);
  const audioUrlRef = useRef(null);
  const audioCtxRef = useRef(null);
  const rafRef = useRef(null);

  const {
    isRecording,
    permissionError,
    start,
    stop,
    cancel,
    clearPermissionError,
  } = useVoiceRecorder();

  const stopAudioAnalysis = useCallback(() => {
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    if (audioCtxRef.current) {
      audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    setAudioLevel(0);
  }, []);

  const releaseAudioUrl = useCallback(() => {
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
  }, []);

  const refreshHealth = useCallback(async () => {
    const res = await checkHealth();
    setHealthStatus(res.ok ? "connected" : "offline");
    return res.ok;
  }, []);

  useEffect(() => {
    refreshHealth();
    return () => {
      stopAudioAnalysis();
      releaseAudioUrl();
    };
  }, [refreshHealth, stopAudioAnalysis, releaseAudioUrl]);

  const startAudioAnalysis = useCallback((audio) => {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const source = ctx.createMediaElementSource(audio);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 64;
      source.connect(analyser);
      analyser.connect(ctx.destination);
      audioCtxRef.current = ctx;

      const data = new Uint8Array(analyser.frequencyBinCount);
      const tick = () => {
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
      if (!turn.audio_base64 || turn.tts_fallback) return Promise.resolve();
      releaseAudioUrl();
      stopAudioAnalysis();

      audioUrlRef.current = base64ToAudioUrl(turn.audio_base64, turn.audio_mime_type);
      const audio = new Audio(audioUrlRef.current);
      audioRef.current = audio;

      return new Promise((resolve) => {
        let settled = false;
        const finish = () => {
          if (settled) return;
          settled = true;
          stopAudioAnalysis();
          releaseAudioUrl();
          resolve();
        };

        audio.onplaying = () => {
          setUiState("speaking");
          startAudioAnalysis(audio);
        };
        audio.onended = finish;
        audio.onerror = finish;
        audio.play().catch(finish);
      });
    },
    [releaseAudioUrl, startAudioAnalysis, stopAudioAnalysis]
  );

  const handleStartCall = useCallback(async () => {
    setErrorMessage("");
    clearPermissionError();
    try {
      const session = await startSession();
      setSessionId(session.session_id);
      setHealthStatus("connected");
      setSupportContext(INITIAL_SUPPORT_CONTEXT);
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
      setHealthStatus("offline");
      setErrorMessage(err.message || "Could not start the call.");
      setUiState("error");
    }
  }, [clearPermissionError]);

  const handleEndCall = useCallback(async () => {
    if (isRecording) cancel();
    audioRef.current?.pause();
    stopAudioAnalysis();
    releaseAudioUrl();

    if (sessionId) {
      try {
        await endSession(sessionId);
      } catch {
        /* best-effort cleanup */
      }
    }

    setSessionId(null);
    setMessages((prev) => [
      ...prev,
      { role: "system", text: "Call ended", timestamp: formatTimestamp() },
    ]);
    setUiState("ended");
  }, [isRecording, cancel, stopAudioAnalysis, releaseAudioUrl, sessionId]);

  const handleCancelRecording = useCallback(() => {
    cancel();
    setErrorMessage("");
    setUiState("idle");
  }, [cancel]);

  const handleRetry = useCallback(async () => {
    setErrorMessage("");
    clearPermissionError();
    await refreshHealth();
    setUiState("idle");
  }, [clearPermissionError, refreshHealth]);

  const handleMicClick = useCallback(async () => {
    if (uiState === "processing" || uiState === "speaking" || !sessionId) return;

    if (!isRecording) {
      const started = await start();
      if (started) {
        setErrorMessage("");
        setUiState("listening");
      } else {
        setUiState("error");
      }
      return;
    }

    const blob = await stop();
    if (!blob || blob.size === 0) {
      setErrorMessage("No audio was captured. Please tap the mic and try speaking again.");
      setUiState("error");
      return;
    }

    setUiState("processing");
    try {
      const turn = await sendVoiceTurn(sessionId, blob);
      const now = formatTimestamp();
      const category = classifyMessageCategory(turn);

      setLastLatency(turn.latency_ms?.total_ms ?? null);
      setSupportContext((prev) => extractSupportContext(prev, turn));
      setMessages((prev) => [
        ...prev,
        ...(turn.transcript ? [{ role: "user", text: turn.transcript, timestamp: now }] : []),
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
        await playResponse(turn);
      }

      if (turn.session_ended) {
        setSessionId(null);
        setMessages((prev) => [
          ...prev,
          { role: "system", text: "Call ended", timestamp: formatTimestamp() },
        ]);
        setUiState("ended");
      } else {
        setUiState("idle");
      }
    } catch (err) {
      if (err.status === 404) {
        setSessionId(null);
        setErrorMessage("This call session has expired. Please start a new call.");
        setUiState("error");
      } else {
        setErrorMessage(err.message || "Could not process your request.");
        setUiState("error");
      }
    }
  }, [uiState, sessionId, isRecording, start, stop, playResponse]);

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

          <CallControls
            hasSession={Boolean(sessionId)}
            isEnded={uiState === "ended"}
            isRecording={isRecording}
            isBusy={uiState === "processing" || uiState === "speaking"}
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
