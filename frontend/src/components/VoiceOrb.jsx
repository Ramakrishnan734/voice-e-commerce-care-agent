const ORB_COPY = {
  idleNoSession: {
    title: "Ready to assist you",
    subtitle: "Start a call to begin speaking",
  },
  idleInCall: {
    title: "Ready to assist you",
    subtitle: "Tap the microphone to start speaking",
  },
  listening: {
    title: "Listening...",
    subtitle: "Tap stop when you finish speaking",
  },
  processing: {
    title: "Processing your request...",
    subtitle: "Understanding your query",
  },
  speaking: {
    title: "Your assistant is speaking...",
    subtitle: "Playing voice response",
  },
  error: {
    title: "Something went wrong",
    subtitle: "Please try again",
  },
  ended: {
    title: "Call ended",
    subtitle: "Start a new call whenever you're ready",
  },
};

export default function VoiceOrb({
  state = "idle",
  hasSession = false,
  audioLevel = 0,
  errorMessage = "",
  onRetry,
}) {
  const copyKey = state === "idle" ? (hasSession ? "idleInCall" : "idleNoSession") : state;
  const copy = ORB_COPY[copyKey] || ORB_COPY.idleNoSession;

  const orbScale = state === "speaking" ? (1 + Math.min(1, Math.max(0, audioLevel)) * 0.09).toFixed(3) : "1";

  return (
    <section className="vc-orb-stage" aria-live="polite">
      <div
        className={`vc-orb-wrapper vc-orb-${state}`}
        style={{ "--audio-scale": orbScale }}
      >
        <div className="vc-orb-ambient" aria-hidden="true" />
        <div className="vc-orb-ring vc-orb-ring-1" aria-hidden="true" />
        <div className="vc-orb-ring vc-orb-ring-2" aria-hidden="true" />

        <div className="vc-orb-core" aria-hidden="true">
          <div className="vc-orb-gradient" />
          <div className="vc-orb-shimmer" />
          <div className="vc-orb-specular" />
          {state === "error" && (
            <div className="vc-orb-error-icon">
              <svg width="28" height="28" viewBox="0 0 24 24" fill="none">
                <path
                  d="M12 8V12.5M12 16H12.01"
                  stroke="currentColor"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                />
              </svg>
            </div>
          )}
        </div>
      </div>

      <div className="vc-orb-copy">
        {state === "listening" && (
          <span className="vc-rec-indicator">
            <span className="vc-rec-dot" aria-hidden="true" />
            Recording audio
          </span>
        )}
        <h1 className="vc-orb-title">{copy.title}</h1>
        <p className="vc-orb-subtitle">
          {state === "error" && errorMessage ? errorMessage : copy.subtitle}
        </p>

        {state === "error" && onRetry && (
          <button type="button" className="vc-btn-retry" onClick={onRetry}>
            Try Again
          </button>
        )}
      </div>
    </section>
  );
}
