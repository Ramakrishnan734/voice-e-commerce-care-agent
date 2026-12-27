export default function CallControls({
  hasSession,
  isEnded,
  isRecording,
  isBusy,
  showStopButton = false,
  onStopSpeaking,
  micLabel,
  onStartCall,
  onMicClick,
  onCancelRecording,
  onEndCall,
}) {
  if (!hasSession) {
    return (
      <div className="vc-controls">
        <button type="button" className="vc-btn-start" onClick={onStartCall}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M22 16.92V19.92C22 20.48 21.56 20.93 21 20.97C20.59 21 20.18 21.02 19.77 21.02C10.97 21.02 3.83 13.88 3.83 5.08C3.83 4.67 3.85 4.26 3.88 3.85C3.92 3.29 4.37 2.85 4.93 2.85H7.93C8.44 2.85 8.87 3.23 8.93 3.74C9.04 4.68 9.26 5.6 9.58 6.47C9.72 6.84 9.62 7.26 9.33 7.54L7.75 9.12C9.15 11.79 11.34 13.98 14.01 15.38L15.59 13.8C15.87 13.51 16.29 13.41 16.66 13.55C17.53 13.87 18.45 14.09 19.39 14.2C19.9 14.26 20.28 14.69 20.28 15.2"
              stroke="currentColor"
              strokeWidth="1.9"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          {isEnded ? "Start New Call" : "Start Call"}
        </button>
      </div>
    );
  }

  return (
    <div className="vc-controls vc-controls-active">
      <div className="vc-mic-row">
        {isRecording && (
          <button
            type="button"
            className="vc-btn-cancel"
            onClick={onCancelRecording}
            aria-label="Cancel recording"
          >
            Cancel
          </button>
        )}

        {showStopButton && onStopSpeaking && (
          <button
            type="button"
            className="vc-btn-stop"
            onClick={onStopSpeaking}
            aria-label="Stop speaking"
          >
            Stop
          </button>
        )}

        <button
          type="button"
          className={`vc-mic-btn ${isRecording ? "recording" : ""}`}
          onClick={onMicClick}
          disabled={isBusy}
          aria-label={micLabel || (isRecording ? "Stop and send" : "Start speaking")}
        >
          {isRecording ? (
            <svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <rect x="6" y="6" width="12" height="12" rx="2.5" />
            </svg>
          ) : (
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <rect x="9" y="3" width="6" height="11" rx="3" stroke="currentColor" strokeWidth="2" />
              <path
                d="M5 10.5C5 14.37 8.13 17.5 12 17.5C15.87 17.5 19 14.37 19 10.5M12 17.5V21M9 21H15"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
              />
            </svg>
          )}
        </button>

        <button type="button" className="vc-btn-end" onClick={onEndCall}>
          End Call
        </button>
      </div>
    </div>
  );
}
