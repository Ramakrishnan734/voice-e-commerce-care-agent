import { useEffect, useId, useMemo, useState } from "react";
import { formatWaterfallText } from "../observability/latencyWaterfall.js";

function formatMetricMs(val) {
  return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(0)} ms` : "n/a";
}

function barPercent(offsetMs, minMs, spanMs) {
  if (typeof offsetMs !== "number" || !Number.isFinite(offsetMs) || spanMs <= 0) return 0;
  return Math.max(0, Math.min(100, ((offsetMs - minMs) / spanMs) * 100));
}

function widthPercent(startMs, endMs, spanMs) {
  if (
    typeof startMs !== "number" ||
    typeof endMs !== "number" ||
    !Number.isFinite(startMs) ||
    !Number.isFinite(endMs) ||
    spanMs <= 0
  ) {
    return 0;
  }
  return Math.max(1.5, Math.min(100, ((endMs - startMs) / spanMs) * 100));
}

function computeDomainBounds(stages, domain) {
  let min = 0;
  let max = 0;
  let hasAny = false;
  for (const s of stages) {
    if (s.clockDomain !== domain) continue;
    if (typeof s.startOffsetMs !== "number" || typeof s.endOffsetMs !== "number") continue;
    if (!hasAny) {
      min = Math.min(0, s.startOffsetMs);
      max = Math.max(s.endOffsetMs, 1);
      hasAny = true;
    } else {
      min = Math.min(min, s.startOffsetMs);
      max = Math.max(max, s.endOffsetMs);
    }
  }
  return { min, max, span: Math.max(1, max - min), hasAny };
}

function DomainTimelineGroup({ title, domain, stages }) {
  const domainStages = stages.filter((s) => s.clockDomain === domain);
  const bounds = computeDomainBounds(domainStages, domain);
  const hasIntervals = bounds.hasAny;
  const visible = domainStages.filter(
    (s) => s.measurementStatus !== "unavailable" || s.note === "text_only_fallback"
  );
  if (visible.length === 0) return null;

  return (
    <div className="vc-wf-group">
      <div className="vc-wf-group-header">
        <span>{title}</span>
        <span className="vc-wf-domain-tag">{domain}</span>
      </div>
      <div className="vc-wf-rows">
        {visible.map((stage) => {
          const isInterval =
            hasIntervals &&
            typeof stage.startOffsetMs === "number" &&
            typeof stage.endOffsetMs === "number";
          const left = isInterval ? barPercent(stage.startOffsetMs, bounds.min, bounds.span) : 0;
          const width = isInterval ? widthPercent(stage.startOffsetMs, stage.endOffsetMs, bounds.span) : 0;
          return (
            <div key={stage.id} className="vc-wf-row">
              <div className="vc-wf-row-label">
                <span>{stage.label}</span>
                {stage.overlapsWith?.length > 0 && (
                  <small className="vc-wf-overlap">overlaps: {stage.overlapsWith.join(", ")}</small>
                )}
              </div>
              <div className="vc-wf-track" aria-hidden="true">
                {isInterval ? (
                  <div
                    className={`vc-wf-bar vc-wf-bar-${stage.group}`}
                    style={{ left: `${left}%`, width: `${width}%` }}
                  />
                ) : (
                  <span className="vc-wf-scalar-dot">scalar</span>
                )}
              </div>
              <div className="vc-wf-row-meta">
                <span className="vc-wf-ms">{formatMetricMs(stage.durationMs)}</span>
                <span className={`vc-wf-status vc-wf-status-${stage.measurementStatus}`}>
                  {stage.measurementStatus}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function LatencyWaterfallPanel({ snapshot }) {
  const [isOpen, setIsOpen] = useState(false);
  const [showRawText, setShowRawText] = useState(false);
  const [selectedTurnKey, setSelectedTurnKey] = useState(null);
  const panelId = useId();

  const turns = useMemo(() => snapshot?.turns || [], [snapshot?.turns]);
  const activeTurnKey = useMemo(() => {
    if (selectedTurnKey && turns.some((t) => t.turnKey === selectedTurnKey)) {
      return selectedTurnKey;
    }
    return snapshot?.latestTurn?.turnKey || null;
  }, [selectedTurnKey, snapshot?.latestTurn?.turnKey, turns]);

  useEffect(() => {
    if (selectedTurnKey && !turns.some((t) => t.turnKey === selectedTurnKey)) {
      setSelectedTurnKey(null);
    }
  }, [selectedTurnKey, turns]);

  const activeTurn = turns.find((t) => t.turnKey === activeTurnKey) || snapshot?.latestTurn || null;
  const sessionSummary = snapshot?.sessionSummary || null;
  const milestones = activeTurn?.milestones || null;
  const unavailableStages = useMemo(
    () =>
      (activeTurn?.stages || []).filter(
        (s) => s.measurementStatus === "unavailable" && s.note !== "text_only_fallback"
      ),
    [activeTurn]
  );

  const rawText = useMemo(
    () => (isOpen && showRawText ? formatWaterfallText(activeTurn) : ""),
    [activeTurn, isOpen, showRawText]
  );

  return (
    <section className="vc-wf-panel" aria-label="Latency waterfall diagnostics">
      <div className="vc-wf-header">
        <button
          type="button"
          className="vc-wf-toggle"
          aria-expanded={isOpen}
          aria-controls={panelId}
          onClick={() => setIsOpen((prev) => !prev)}
        >
          <span className="vc-wf-title">Latency Waterfall</span>
          <span className="vc-wf-summary-pill">
            {activeTurn
              ? `Turn ${activeTurn.turnKey} · ${formatMetricMs(milestones?.clientPerceivedTtfaMs?.valueMs)}`
              : "No turns yet"}
          </span>
          <span className="vc-wf-chevron" aria-hidden="true">
            {isOpen ? "Hide" : "Show"}
          </span>
        </button>
      </div>

      {isOpen && (
        <div id={panelId} className="vc-wf-body" role="region" aria-label="Latency breakdown details">
          <div className="vc-wf-session-row">
            <span>Session Create: {formatMetricMs(sessionSummary?.sessionCreateMs)}</span>
            <span>WS Handshake: {formatMetricMs(sessionSummary?.wsHandshakeMs)}</span>
            <span>WS Ready: {formatMetricMs(sessionSummary?.wsReadinessMs)}</span>
            <span>
              RTT: {formatMetricMs(sessionSummary?.rttMs)}
              {sessionSummary?.hasHeartbeatSync ? " (synced)" : " (unsynced)"}
            </span>
          </div>

          {turns.length === 0 ? (
            <p className="vc-wf-empty">Speak or submit an OTP step to inspect measured turn timings.</p>
          ) : (
            <>
              <div className="vc-wf-toolbar">
                <label className="vc-wf-select-label">
                  Turn:
                  <select
                    className="vc-wf-select"
                    value={activeTurn?.turnKey || ""}
                    onChange={(e) => setSelectedTurnKey(e.target.value)}
                  >
                    {turns.map((t) => (
                      <option key={t.turnKey} value={t.turnKey}>
                        {t.turnKey} ({t.turnKind}, {t.outcome}, e{t.connectionEpoch})
                      </option>
                    ))}
                  </select>
                </label>

                <button
                  type="button"
                  className="vc-wf-raw-btn"
                  onClick={() => setShowRawText((prev) => !prev)}
                >
                  {showRawText ? "Hide text report" : "View text report"}
                </button>
              </div>

              {activeTurn && (
                <>
                  <div className="vc-wf-metrics-grid">
                    <div className="vc-wf-metric-card">
                      <span className="vc-wf-metric-label">Client TTFA</span>
                      <strong className="vc-wf-metric-value">
                        {formatMetricMs(milestones?.clientPerceivedTtfaMs?.valueMs)}
                      </strong>
                      <small className="vc-wf-metric-sub">
                        {milestones?.clientPerceivedTtfaMs?.measurementStatus === "invalid"
                          ? "invalid"
                          : milestones?.clientPerceivedTtfaMs?.anchorEvent || "unavailable"}
                      </small>
                    </div>
                    <div className="vc-wf-metric-card">
                      <span className="vc-wf-metric-label">Calibrated E2E</span>
                      <strong className="vc-wf-metric-value">
                        {formatMetricMs(milestones?.calibratedE2eAudibleTtfaMs?.valueMs)}
                      </strong>
                      <small className="vc-wf-metric-sub">
                        {milestones?.calibratedE2eAudibleTtfaMs?.measurementStatus === "invalid"
                          ? milestones?.calibratedE2eAudibleTtfaMs?.reason || "invalid"
                          : typeof milestones?.calibratedE2eAudibleTtfaMs?.uncertaintyMs === "number"
                            ? `±${milestones.calibratedE2eAudibleTtfaMs.uncertaintyMs.toFixed(1)} ms (est)`
                            : milestones?.calibratedE2eAudibleTtfaMs?.reason || "unavailable"}
                      </small>
                    </div>
                    <div className="vc-wf-metric-card">
                      <span className="vc-wf-metric-label">Server TTFA</span>
                      <strong className="vc-wf-metric-value">
                        {formatMetricMs(milestones?.serverE2eTtfaMs?.valueMs)}
                      </strong>
                      <small className="vc-wf-metric-sub">
                        {milestones?.serverE2eTtfaMs?.measurementStatus || "unavailable"}
                      </small>
                    </div>
                    <div className="vc-wf-metric-card">
                      <span className="vc-wf-metric-label">LLM TTFT</span>
                      <strong className="vc-wf-metric-value">
                        {formatMetricMs(milestones?.firstTokenMs?.valueMs)}
                      </strong>
                      <small className="vc-wf-metric-sub">
                        {milestones?.firstTokenMs?.note || milestones?.firstTokenMs?.measurementStatus || "n/a"}
                      </small>
                    </div>
                    <div className="vc-wf-metric-card">
                      <span className="vc-wf-metric-label">Audio Startup</span>
                      <strong className="vc-wf-metric-value">
                        {formatMetricMs(milestones?.frontendAudioStartupMs?.valueMs)}
                      </strong>
                      <small className="vc-wf-metric-sub">
                        {milestones?.frontendAudioStartupMs?.measurementStatus || "unavailable"}
                      </small>
                    </div>
                    <div className="vc-wf-metric-card">
                      <span className="vc-wf-metric-label">Bottleneck</span>
                      <strong className="vc-wf-metric-value">
                        {activeTurn.bottleneck ? formatMetricMs(activeTurn.bottleneck.durationMs) : "n/a"}
                      </strong>
                      <small className="vc-wf-metric-sub">
                        {activeTurn.bottleneck ? activeTurn.bottleneck.stageId : "none"}
                      </small>
                    </div>
                  </div>

                  <DomainTimelineGroup
                    title="Frontend Monotonic Timeline"
                    domain="frontend_monotonic"
                    stages={activeTurn.stages}
                  />
                  <DomainTimelineGroup
                    title="Backend Monotonic Timeline"
                    domain="backend_monotonic"
                    stages={activeTurn.stages}
                  />
                  <DomainTimelineGroup
                    title="Backend-Reported Durations"
                    domain="backend_reported"
                    stages={activeTurn.stages}
                  />

                  {unavailableStages.length > 0 && (
                    <p className="vc-wf-note">
                      Unavailable stages: {unavailableStages.map((s) => s.id).join(", ")}
                    </p>
                  )}

                  {activeTurn.warnings?.length > 0 && (
                    <div className="vc-wf-warnings" role="status">
                      Warnings: {activeTurn.warnings.join(" · ")}
                    </div>
                  )}

                  {showRawText && <pre className="vc-wf-raw">{rawText}</pre>}
                </>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
