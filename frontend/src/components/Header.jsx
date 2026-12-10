export default function Header({ healthStatus, callState, hasSession }) {
  const connectionLabel =
    healthStatus === "connected"
      ? "Connected"
      : healthStatus === "offline"
        ? "Offline"
        : "Checking…";

  const callLabel =
    callState === "ended"
      ? "Call Ended"
      : hasSession
        ? "In Call"
        : "Standby";

  return (
    <header className="vc-header">
      <div className="vc-header-inner">
        <div className="vc-brand">
          <div className="vc-logo" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
              <path
                d="M4 12H6.5M9.5 7V17M14.5 4V20M19.5 9V15"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
              />
            </svg>
          </div>
          <div className="vc-brand-text">
            <span className="vc-brand-name">VoiceCare</span>
            <span className="vc-brand-sub">AI Customer Care</span>
          </div>
        </div>

        <div className="vc-header-status">
          <span className={`vc-pill vc-conn vc-conn-${healthStatus}`} title="Backend connection status">
            <span className="vc-dot" aria-hidden="true" />
            {connectionLabel}
          </span>
          <span
            className={`vc-pill vc-call-badge ${hasSession ? "active" : ""} ${callState === "ended" ? "ended" : ""}`}
          >
            {callLabel}
          </span>
        </div>
      </div>
    </header>
  );
}
