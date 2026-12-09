import { useCallback, useEffect, useRef, useState } from "react";
import { base64ToAudioUrl, endSession, sendVoiceTurn, startSession } from "./api/voiceApi.js";
import { useVoiceRecorder } from "./hooks/useVoiceRecorder.js";

const STATUS_LABELS = {
  idle: "Start a call to begin",
  ready: "Tap the mic and speak",
  recording: "Listening… tap again to send",
  processing: "Thinking…",
  speaking: "Speaking…",
  error: "Something went wrong",
};

export default function App() {
  const [sessionId, setSessionId] = useState(null);
  const [uiState, setUiState] = useState("idle");
  const [messages, setMessages] = useState([]);
  const [errorMessage, setErrorMessage] = useState("");
  const [lastLatency, setLastLatency] = useState(null);
  const audioRef = useRef(null);
  const audioUrlRef = useRef(null);
  const { isRecording, permissionError, start, stop } = useVoiceRecorder();

  const releaseAudioUrl = () => {
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
  };

  useEffect(() => () => releaseAudioUrl(), []);

  const handleStartCall = useCallback(async () => {
    setErrorMessage("");
    try {
      const session = await startSession();
      setSessionId(session.session_id);
      setMessages([]);
      setLastLatency(null);
      setUiState("ready");
    } catch (err) {
      setErrorMessage(err.message || "Could not start the call.");
      setUiState("error");
    }
  }, []);

  const handleEndCall = useCallback(async () => {
    audioRef.current?.pause();
    if (sessionId) {
      try {
        await endSession(sessionId);
      } catch {
        /* best-effort cleanup */
      }
    }
    setSessionId(null);
    setUiState("idle");
  }, [sessionId]);

  const playResponse = useCallback((turn) => {
    if (!turn.audio_base64 || turn.tts_fallback) return Promise.resolve();
    releaseAudioUrl();
    audioUrlRef.current = base64ToAudioUrl(turn.audio_base64, turn.audio_mime_type);
    const audio = new Audio(audioUrlRef.current);
    audioRef.current = audio;
    return new Promise((resolve) => {
      audio.onended = resolve;
      audio.onerror = resolve;
      audio.play().catch(resolve);
    });
  }, []);

  const handleMicClick = useCallback(async () => {
    if (uiState === "processing" || uiState === "speaking" || !sessionId) return;

    if (!isRecording) {
      const started = await start();
      if (started) {
        setErrorMessage("");
        setUiState("recording");
      } else {
        setUiState("error");
      }
      return;
    }

    const blob = await stop();
    if (!blob || blob.size === 0) {
      setErrorMessage("No audio was captured. Please try again.");
      setUiState("ready");
      return;
    }

    setUiState("processing");
    try {
      const turn = await sendVoiceTurn(sessionId, blob);
      setLastLatency(turn.latency_ms?.total_ms ?? null);
      setMessages((prev) => [
        ...prev,
        ...(turn.transcript ? [{ role: "user", text: turn.transcript }] : []),
        { role: "assistant", text: turn.response_text, fallback: turn.tts_fallback, status: turn.status },
      ]);

      if (turn.audio_base64 && !turn.tts_fallback) {
        setUiState("speaking");
        await playResponse(turn);
      }

      if (turn.session_ended) {
        setSessionId(null);
        setUiState("idle");
      } else {
        setUiState("ready");
      }
    } catch (err) {
      if (err.status === 404) {
        setSessionId(null);
        setErrorMessage("The call session has ended. Please start a new call.");
        setUiState("idle");
      } else {
        setErrorMessage(err.message || "Could not process your request.");
        setUiState("error");
      }
    }
  }, [uiState, sessionId, isRecording, start, stop, playResponse]);

  const label = STATUS_LABELS[uiState];
  const micDisabled = !sessionId || uiState === "processing" || uiState === "speaking";

  return (
    <main className="app">
      <h1>Voice Customer Care</h1>
      <p className={`status status-${uiState}`} role="status">
        {label}
      </p>

      <div className="controls">
        {!sessionId ? (
          <button className="btn primary" onClick={handleStartCall}>
            Start Call
          </button>
        ) : (
          <>
            <button
              className={`mic ${isRecording ? "recording" : ""}`}
              onClick={handleMicClick}
              disabled={micDisabled}
              aria-label={isRecording ? "Stop and send" : "Start speaking"}
            >
              {isRecording ? "■" : "🎤"}
            </button>
            <button className="btn danger" onClick={handleEndCall}>
              End Call
            </button>
          </>
        )}
      </div>

      {(errorMessage || permissionError) && (
        <p className="error" role="alert">
          {errorMessage || permissionError}
        </p>
      )}

      <section className="transcript" aria-label="Conversation">
        {messages.map((m, i) => (
          <div key={i} className={`bubble ${m.role}`}>
            <span className="who">{m.role === "user" ? "You" : "Agent"}</span>
            <p>{m.text}</p>
            {m.fallback && <small>Audio unavailable — showing text only.</small>}
          </div>
        ))}
      </section>

      {lastLatency !== null && <footer className="latency">Last response: {Math.round(lastLatency)} ms</footer>}
    </main>
  );
}
