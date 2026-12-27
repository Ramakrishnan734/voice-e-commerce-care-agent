import { useEffect, useRef } from "react";

export default function ConversationTranscript({ messages, lastLatencyMs, interimTranscript = "" }) {
  const endRef = useRef(null);

  useEffect(() => {
    const prefersReducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    endRef.current?.scrollIntoView({ behavior: prefersReducedMotion ? "auto" : "smooth" });
  }, [messages.length, interimTranscript]);

  return (
    <aside className="vc-transcript-panel" aria-label="Conversation transcript">
      <div className="vc-transcript-header">
        <span className="vc-transcript-title">Conversation</span>
        {lastLatencyMs !== null && (
          <span className="vc-latency-pill">{(lastLatencyMs / 1000).toFixed(2)}s</span>
        )}
      </div>

      <div className="vc-transcript-body">
        {messages.length === 0 && !interimTranscript ? (
          <div className="vc-transcript-empty">
            <p>Your conversation will appear here once you start speaking.</p>
          </div>
        ) : (
          <>
            {messages.map((msg, idx) => {
              if (msg.role === "system") {
                return (
                  <div key={idx} className="vc-msg-system">
                    <span>{msg.text}</span>
                    {msg.timestamp && <time>{msg.timestamp}</time>}
                  </div>
                );
              }

              return (
                <div
                  key={idx}
                  className={`vc-msg ${msg.role === "user" ? "vc-msg-user" : "vc-msg-assistant"}`}
                >
                  <div className="vc-msg-meta">
                    <span className={`vc-msg-badge vc-badge-${msg.category || msg.role}`}>
                      {msg.role === "user" ? "You" : msg.categoryLabel || "Assistant"}
                    </span>
                    {msg.timestamp && <time className="vc-msg-time">{msg.timestamp}</time>}
                  </div>
                  <p className="vc-msg-text">{msg.text}</p>
                  {msg.fallback && (
                    <small className="vc-msg-fallback">
                      Voice playback unavailable — showing text response.
                    </small>
                  )}
                  {msg.warning && (
                    <small className="vc-msg-warning">{msg.warning}</small>
                  )}
                </div>
              );
            })}
            {interimTranscript && (
              <div className="vc-msg vc-msg-user vc-msg-interim">
                <div className="vc-msg-meta">
                  <span className="vc-msg-badge vc-badge-user">Listening</span>
                </div>
                <p className="vc-msg-text">{interimTranscript}</p>
              </div>
            )}
          </>
        )}
        <div ref={endRef} />
      </div>
    </aside>
  );
}
