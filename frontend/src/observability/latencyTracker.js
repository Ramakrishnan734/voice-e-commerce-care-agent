/**
 * VoiceCare v2 — Milestone 27 Bounded Correlated LatencyTracker.
 *
 * Pure JS, zero React/DOM dependencies, injectable monotonic & wall clocks.
 * Enforces Rev 4 correlation invariants (M27-ARCH-H2, H4, M1, R2-M1, R2-M2,
 * R2-L1, R3-M1), singleton deduplication, reserved terminal event slots,
 * finalized-first bounded eviction, and StrictMode-safe resetForMount()/dispose().
 */

import {
  CLOCK_DOMAINS,
  MAX_EVENTS_PER_TURN,
  MAX_NORMAL_EVENTS_PER_TURN,
  MAX_SESSION_EVENTS,
  MAX_TURNS_RETAINED,
  MAX_WARNINGS_PER_TURN,
  MEASUREMENT_STATUS,
  SINGLETON_EVENT_NAMES,
  TERMINAL_EVENT_NAMES,
  UINT32_MOD,
  createLatencyEvent,
  flattenServerWaterfallPayload,
  signedMod32Delta,
} from "./latencySchema.js";
import { buildSessionSummary, buildTurnWaterfall } from "./latencyWaterfall.js";

function defaultNowFn() {
  return typeof globalThis.performance !== "undefined" && typeof globalThis.performance.now === "function"
    ? globalThis.performance.now()
    : Date.now();
}

function defaultWallNowFn() {
  return Date.now();
}

function makeEmptyCounters() {
  return {
    uplinkFrames: 0,
    partialCount: 0,
    tokenCount: 0,
    audioChunks: 0,
    audioBytes: 0,
    duplicateEventCount: 0,
  };
}

function isFinalizedOutcome(outcome) {
  return outcome !== "open";
}

export class LatencyTracker {
  constructor(options = {}) {
    this.nowFn = options.nowFn ?? defaultNowFn;
    this.wallNowFn = options.wallNowFn ?? defaultWallNowFn;
    this.maxTurnsRetained = options.maxTurnsRetained ?? MAX_TURNS_RETAINED;
    this.maxNormalEventsPerTurn = options.maxNormalEventsPerTurn ?? MAX_NORMAL_EVENTS_PER_TURN;
    this.maxEventsPerTurn = options.maxEventsPerTurn ?? MAX_EVENTS_PER_TURN;
    this.maxSessionEvents = options.maxSessionEvents ?? MAX_SESSION_EVENTS;
    this.maxWarningsPerTurn = options.maxWarningsPerTurn ?? MAX_WARNINGS_PER_TURN;

    this._initFreshState();
  }

  _initFreshState() {
    this.disposed = false;
    this.sessionId = null;
    this.connectionEpoch = 0;
    this.nextEventSeq = 1;
    this.nextTurnSeq = 1;

    this.sessionEvents = [];
    this.turnByKey = new Map();
    this.turnOrder = []; // oldest -> newest turnKey

    this.turnKeyByServerTurnId = new Map();
    this.turnKeyByGeneration = new Map();
    this.activeCaptureTurnKey = null;
    this.pendingInputEndTurnKey = null;
    this.lastBoundSpeechTurnKey = null;
    this.inFlightOtpTurnKey = null;
    this.playingOtpTurnKey = null;
    this.lastVadSpeechStart = null;
    this.pendingBargeInInterruptedTurnKey = null;

    this.calibration = {
      epoch: null,
      rttMs: null,
      serverOffsetMs: null,
      anchorFeMs: null,
      anchorServerTsMs: null,
      receivedAtMs: null,
    };

    this.sessionCounters = {
      uplinkFrames: 0,
      staleEventsIgnored: 0,
      droppedSessionEvents: 0,
      evictedTurns: 0,
    };
  }

  resetForMount() {
    // React 18 StrictMode unmount/remount safety: never remain permanently latched disposed.
    this.disposed = false;
  }

  resetForNewCall() {
    this._initFreshState();
  }

  setSessionId(sessionId) {
    this.sessionId = typeof sessionId === "string" && sessionId ? sessionId : null;
  }

  _epochTurnKey(epoch, turnId) {
    return `${epoch}:${turnId}`;
  }

  _epochGenKey(epoch, generationId) {
    return `${epoch}:${generationId}`;
  }

  _nextEventId() {
    const id = `lat-evt-${String(this.nextEventSeq).padStart(6, "0")}`;
    this.nextEventSeq += 1;
    return id;
  }

  _addWarning(turn, warning) {
    if (!turn || !warning) return;
    if (turn.warnings.has(warning)) return;
    if (turn.warnings.size < this.maxWarningsPerTurn) {
      turn.warnings.add(warning);
    }
  }

  _createTurn({ turnKind = "speech", connectionEpoch = this.connectionEpoch, turnId = null, generationId = 0 } = {}) {
    const turnKey = `t-${String(this.nextTurnSeq).padStart(3, "0")}`;
    this.nextTurnSeq += 1;
    const shortTag =
      typeof this.sessionId === "string" && this.sessionId.trim()
        ? this.sessionId.replace(/[^a-zA-Z0-9]/g, "").slice(0, 8) || "nosess"
        : "nosess";
    const turn = {
      turnKey,
      turnKind,
      sessionId: this.sessionId,
      connectionEpoch,
      turnId,
      responseId: null,
      generationId: Number.isInteger(generationId) && generationId >= 0 ? generationId : 0,
      traceId: `${shortTag}:e${connectionEpoch}:${turnKey}`,
      outcome: "open",
      startedAtWallMs: this.wallNowFn(),
      events: [],
      byName: Object.create(null),
      warnings: new Set(),
      counters: makeEmptyCounters(),
      droppedEventCount: 0,
      bargeInVadStartBackendMs: null,
    };

    this.turnByKey.set(turnKey, turn);
    this.turnOrder.push(turnKey);
    this._enforceTurnCap();
    return turn;
  }

  _enforceTurnCap() {
    while (this.turnOrder.length > this.maxTurnsRetained) {
      // Prefer evicting oldest finalized turn before any open turn.
      let evictIdx = this.turnOrder.findIndex((key) => {
        const t = this.turnByKey.get(key);
        return t && isFinalizedOutcome(t.outcome);
      });
      if (evictIdx === -1) {
        evictIdx = 0;
      }
      const [evictedKey] = this.turnOrder.splice(evictIdx, 1);
      this._removeTurnReferences(evictedKey);
      this.turnByKey.delete(evictedKey);
      this.sessionCounters.evictedTurns += 1;
    }
  }

  _removeTurnReferences(turnKey) {
    for (const [k, v] of this.turnKeyByServerTurnId.entries()) {
      if (v === turnKey) this.turnKeyByServerTurnId.delete(k);
    }
    for (const [k, v] of this.turnKeyByGeneration.entries()) {
      if (v === turnKey) this.turnKeyByGeneration.delete(k);
    }
    if (this.activeCaptureTurnKey === turnKey) this.activeCaptureTurnKey = null;
    if (this.pendingInputEndTurnKey === turnKey) this.pendingInputEndTurnKey = null;
    if (this.lastBoundSpeechTurnKey === turnKey) this.lastBoundSpeechTurnKey = null;
    if (this.inFlightOtpTurnKey === turnKey) this.inFlightOtpTurnKey = null;
    if (this.playingOtpTurnKey === turnKey) this.playingOtpTurnKey = null;
    if (this.lastVadSpeechStart?.turnKey === turnKey) this.lastVadSpeechStart = null;
    if (this.pendingBargeInInterruptedTurnKey === turnKey) {
      this.pendingBargeInInterruptedTurnKey = null;
    }
  }

  _bindServerTurnId(turn, turnId) {
    if (!turn || typeof turnId !== "string" || !turnId) return;
    if (!turn.turnId) turn.turnId = turnId;
    const key = this._epochTurnKey(turn.connectionEpoch, turnId);
    if (!this.turnKeyByServerTurnId.has(key)) {
      this.turnKeyByServerTurnId.set(key, turn.turnKey);
    }
  }

  _bindGeneration(turn, generationId) {
    if (!turn || !Number.isInteger(generationId) || generationId <= 0) return;
    const key = this._epochGenKey(turn.connectionEpoch, generationId);
    const existing = this.turnKeyByGeneration.get(key);
    if (existing && existing !== turn.turnKey) {
      this._addWarning(turn, "gen_rebind_conflict");
      return;
    }
    this.turnKeyByGeneration.set(key, turn.turnKey);
    if (turn.generationId === 0 || generationId > turn.generationId) {
      turn.generationId = generationId;
    }
  }

  _consumeUnboundCaptureTurn() {
    if (this.activeCaptureTurnKey && this.turnByKey.has(this.activeCaptureTurnKey)) {
      const key = this.activeCaptureTurnKey;
      this.activeCaptureTurnKey = null;
      return this.turnByKey.get(key);
    }
    this.activeCaptureTurnKey = null;
    if (this.pendingInputEndTurnKey && this.turnByKey.has(this.pendingInputEndTurnKey)) {
      const key = this.pendingInputEndTurnKey;
      this.pendingInputEndTurnKey = null;
      return this.turnByKey.get(key);
    }
    this.pendingInputEndTurnKey = null;
    return null;
  }

  _appendSessionEvent(params) {
    if (this.disposed) return null;
    const ev = createLatencyEvent({
      eventId: this._nextEventId(),
      sessionId: this.sessionId,
      connectionEpoch: params.connectionEpoch ?? this.connectionEpoch,
      turnKey: null,
      wallClockMs: this.wallNowFn(),
      monotonicMs: this.nowFn(),
      ...params,
    });
    if (!ev) return null;
    this.sessionEvents.push(ev);
    if (this.sessionEvents.length > this.maxSessionEvents) {
      this.sessionEvents.shift();
      this.sessionCounters.droppedSessionEvents += 1;
    }
    return ev;
  }

  _appendTurnEvent(turn, params) {
    if (this.disposed || !turn) return null;
    if (params.turnId) this._bindServerTurnId(turn, params.turnId);
    if (params.responseId && !turn.responseId) turn.responseId = params.responseId;

    // Singleton duplicate check: preserve first valid timestamp.
    if (SINGLETON_EVENT_NAMES.has(params.eventName) && turn.byName[params.eventName]) {
      turn.counters.duplicateEventCount += 1;
      this._addWarning(turn, `duplicate_event:${params.eventName}`);
      return null;
    }

    const isTerminal = TERMINAL_EVENT_NAMES.has(params.eventName);
    if (
      (!isTerminal && turn.events.length >= this.maxNormalEventsPerTurn) ||
      turn.events.length >= this.maxEventsPerTurn
    ) {
      turn.droppedEventCount += 1;
      this._addWarning(turn, "event_cap_reached");
      return null;
    }

    const ev = createLatencyEvent({
      eventId: this._nextEventId(),
      sessionId: turn.sessionId ?? this.sessionId,
      connectionEpoch: turn.connectionEpoch,
      turnKey: turn.turnKey,
      turnId: params.turnId ?? turn.turnId,
      responseId: params.responseId ?? turn.responseId,
      generationId: params.generationId ?? turn.generationId,
      wallClockMs: this.wallNowFn(),
      monotonicMs: this.nowFn(),
      ...params,
    });
    if (!ev) return null;
    turn.events.push(ev);
    if (!turn.byName[ev.eventName]) {
      turn.byName[ev.eventName] = ev;
    }
    return ev;
  }

  _lookupTurnByServerTurn(epoch, turnId) {
    if (typeof turnId !== "string" || !turnId) return null;
    const key = this.turnKeyByServerTurnId.get(this._epochTurnKey(epoch, turnId));
    return key ? this.turnByKey.get(key) || null : null;
  }

  _lookupTurnByGen(epoch, generationId) {
    if (!Number.isInteger(generationId) || generationId <= 0) return null;
    const key = this.turnKeyByGeneration.get(this._epochGenKey(epoch, generationId));
    return key ? this.turnByKey.get(key) || null : null;
  }

  _setOutcomeIfOpen(turn, outcome) {
    if (!turn) return;
    if (turn.outcome === "open") {
      turn.outcome = outcome;
    }
  }

  onEpochChange(epoch, { isReconnect = false } = {}) {
    if (this.disposed) return;
    if (isReconnect || this.connectionEpoch > 0) {
      this.finalizeOpenTurns("reconnect");
    }
    this.connectionEpoch = Number.isInteger(epoch) && epoch >= 0 ? epoch : this.connectionEpoch + 1;
    this.turnKeyByServerTurnId.clear();
    this.turnKeyByGeneration.clear();
    this.activeCaptureTurnKey = null;
    this.pendingInputEndTurnKey = null;
    this.lastBoundSpeechTurnKey = null;
    this.lastVadSpeechStart = null;
    this.pendingBargeInInterruptedTurnKey = null;
    this.calibration = {
      epoch: this.connectionEpoch,
      rttMs: null,
      serverOffsetMs: null,
      anchorFeMs: null,
      anchorServerTsMs: null,
      receivedAtMs: null,
    };
    this._appendSessionEvent({
      eventName: "ws.connect_started",
      connectionEpoch: this.connectionEpoch,
      component: "frontend_ws",
      stage: "ws_connect",
      source: "local_hook",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { is_reconnect: Boolean(isReconnect) },
    });
  }

  clearCalibration() {
    this.calibration = {
      epoch: this.connectionEpoch,
      rttMs: null,
      serverOffsetMs: null,
      anchorFeMs: null,
      anchorServerTsMs: null,
      receivedAtMs: null,
    };
  }

  recordHeartbeatPong(cal) {
    if (this.disposed || !cal || cal.epoch !== this.connectionEpoch) return;
    this.calibration = {
      epoch: cal.epoch,
      rttMs: cal.rttMs,
      serverOffsetMs: cal.serverOffsetMs,
      anchorFeMs: cal.anchorFeMs,
      anchorServerTsMs: cal.anchorServerTsMs,
      receivedAtMs: cal.receivedAtMs,
    };
    this._appendSessionEvent({
      eventName: "ws.pong",
      connectionEpoch: cal.epoch,
      component: "frontend_ws",
      stage: "ws_heartbeat",
      source: "ws_control",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: {
        rtt_ms: cal.rttMs,
        server_offset_ms: cal.serverOffsetMs,
      },
    });
  }

  recordSessionEvent(eventName, { connectionEpoch = this.connectionEpoch, backendMonotonicMs = null, component = "frontend_session", stage = "session", source = "local_hook", metadata = {}, turnId = null } = {}) {
    if (this.disposed) return null;
    // M27-ARCH-R2-L1: route session.error to a turn ONLY on matching env.turn_id.
    if (eventName === "session.error" && typeof turnId === "string" && turnId) {
      const turn = this._lookupTurnByServerTurn(connectionEpoch, turnId);
      if (turn && turn.outcome === "open") {
        const ev = this._appendTurnEvent(turn, {
          eventName,
          turnId,
          backendMonotonicMs,
          component: "backend_session",
          stage: "error",
          source: "ws_control",
          clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
          metadata,
        });
        if (metadata?.recoverable === false) {
          turn.outcome = "failed";
        }
        return ev;
      }
    }
    return this._appendSessionEvent({
      eventName,
      connectionEpoch,
      backendMonotonicMs,
      component,
      stage,
      source,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata,
    });
  }

  recordStaleIgnored() {
    this.sessionCounters.staleEventsIgnored += 1;
  }

  incrementUplinkFrame() {
    if (this.disposed) return;
    this.sessionCounters.uplinkFrames += 1;
    const capKey = this.activeCaptureTurnKey;
    if (capKey) {
      const turn = this.turnByKey.get(capKey);
      if (turn) {
        if (!turn.byName["capture.first_frame_sent"]) {
          this._appendTurnEvent(turn, {
            eventName: "capture.first_frame_sent",
            component: "frontend_capture",
            stage: "capture_utterance",
            source: "audio_callback",
            clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
          });
        }
        turn.counters.uplinkFrames += 1;
      }
    }
  }

  recordCaptureEvent(eventName, { metadata = {} } = {}) {
    if (this.disposed) return null;
    if (eventName === "capture.start_requested") {
      this.pendingInputEndTurnKey = null;
      const turn = this._createTurn({ turnKind: "speech", connectionEpoch: this.connectionEpoch });
      this.activeCaptureTurnKey = turn.turnKey;
      return this._appendTurnEvent(turn, {
        eventName,
        component: "frontend_capture",
        stage: "capture_setup",
        source: "local_hook",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata,
      });
    }
    if (eventName === "capture.ready") {
      let turn = this.activeCaptureTurnKey ? this.turnByKey.get(this.activeCaptureTurnKey) : null;
      if (!turn) {
        turn = this._createTurn({ turnKind: "speech", connectionEpoch: this.connectionEpoch });
        this.activeCaptureTurnKey = turn.turnKey;
      }
      return this._appendTurnEvent(turn, {
        eventName,
        component: "frontend_capture",
        stage: "capture_setup",
        source: "local_hook",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata,
      });
    }
    if (eventName === "capture.cancelled" || eventName === "capture.ended") {
      const turn =
        (this.activeCaptureTurnKey && this.turnByKey.get(this.activeCaptureTurnKey)) ||
        (this.pendingInputEndTurnKey && this.turnByKey.get(this.pendingInputEndTurnKey)) ||
        null;
      this.activeCaptureTurnKey = null;
      this.pendingInputEndTurnKey = null;
      this.lastBoundSpeechTurnKey = null;
      if (turn) {
        const ev = this._appendTurnEvent(turn, {
          eventName,
          component: "frontend_capture",
          stage: "capture_utterance",
          source: "local_hook",
          clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
          metadata,
        });
        this._setOutcomeIfOpen(turn, eventName === "capture.cancelled" ? "interrupted" : "incomplete");
        return ev;
      }
      return this._appendSessionEvent({
        eventName,
        component: "frontend_capture",
        stage: "capture_utterance",
        source: "local_hook",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata,
      });
    }

    // capture.start_flush, capture.flush_completed, capture.input_end_sent
    let turn = null;
    let fromActiveCapture = false;
    if (this.activeCaptureTurnKey && this.turnByKey.has(this.activeCaptureTurnKey)) {
      turn = this.turnByKey.get(this.activeCaptureTurnKey);
      fromActiveCapture = true;
    } else if (this.lastBoundSpeechTurnKey && this.turnByKey.has(this.lastBoundSpeechTurnKey)) {
      const candidate = this.turnByKey.get(this.lastBoundSpeechTurnKey);
      if (candidate && !candidate.byName["turn.agent_result"] && !candidate.byName["playback.first_audio_played"]) {
        turn = candidate;
      }
    }

    if (!turn) {
      return this._appendSessionEvent({
        eventName,
        component: "frontend_capture",
        stage: "capture_flush_wait",
        source: "local_hook",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata,
      });
    }

    const ev = this._appendTurnEvent(turn, {
      eventName,
      component: "frontend_capture",
      stage: eventName === "capture.input_end_sent" ? "capture_utterance" : "capture_flush_wait",
      source: "local_hook",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata,
    });
    if (eventName === "capture.input_end_sent" && fromActiveCapture) {
      this.activeCaptureTurnKey = null;
      this.pendingInputEndTurnKey = turn.turnKey;
    }
    return ev;
  }

  /**
   * M27-ARCH-H2: vad.* events NEVER bind turnKeyByGeneration (pre-handoff stt_gen hazard).
   */
  recordVadEvent(eventName, env, epoch = this.connectionEpoch, { vadEnabled = true } = {}) {
    if (this.disposed) return null;
    const turnId = env?.turn_id || null;
    const payload = env?.payload || {};
    let turn = turnId ? this._lookupTurnByServerTurn(epoch, turnId) : null;

    if (eventName === "vad.speech_start") {
      if (!turn) {
        turn = this._consumeUnboundCaptureTurn();
        if (!turn) {
          turn = this._createTurn({ turnKind: "speech", connectionEpoch: epoch, turnId });
        }
        if (turnId) this._bindServerTurnId(turn, turnId);
        this.lastBoundSpeechTurnKey = turn.turnKey;
      }
      if (
        !turn.byName["vad.speech_start"] &&
        typeof env?.ts_ms === "number" &&
        Number.isFinite(env.ts_ms) &&
        env.ts_ms >= 0 &&
        env.ts_ms < UINT32_MOD
      ) {
        const vadStartMs = Math.floor(env.ts_ms);
        this.lastVadSpeechStart = { epoch, turnKey: turn.turnKey, backendMonotonicMs: vadStartMs };
        if (this.pendingBargeInInterruptedTurnKey) {
          const interruptedTurn = this.turnByKey.get(this.pendingBargeInInterruptedTurnKey);
          if (
            interruptedTurn &&
            interruptedTurn.connectionEpoch === epoch &&
            interruptedTurn.turnKey !== turn.turnKey &&
            interruptedTurn.bargeInVadStartBackendMs === null
          ) {
            const ownStart = interruptedTurn.byName?.["vad.speech_start"]?.backendMonotonicMs;
            const interruptTs = interruptedTurn.byName?.["response.interrupted"]?.backendMonotonicMs;
            const validInterruptTs =
              typeof interruptTs === "number" &&
              Number.isFinite(interruptTs) &&
              interruptTs >= 0 &&
              interruptTs < UINT32_MOD;
            const newerThanOwn =
              typeof ownStart !== "number" || signedMod32Delta(vadStartMs - ownStart) > 0;
            const withinWindow =
              validInterruptTs &&
              Math.abs(signedMod32Delta(interruptTs - vadStartMs)) <= 10000;
            if (newerThanOwn && withinWindow) {
              interruptedTurn.bargeInVadStartBackendMs = vadStartMs;
              this.lastVadSpeechStart = null;
            }
          }
          this.pendingBargeInInterruptedTurnKey = null;
        }
      }
      return this._appendTurnEvent(turn, {
        eventName,
        turnId,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_vad",
        stage: "vad_onset",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          frame_seq: payload.frame_seq,
          vad_onset_ms: payload.vad_onset_ms,
          probability: payload.probability,
        },
      });
    }

    // vad.speech_end
    if (!turn) {
      turn = this._consumeUnboundCaptureTurn();
      if (!turn) {
        turn = this._createTurn({ turnKind: "speech", connectionEpoch: epoch, turnId });
        if (vadEnabled) this._addWarning(turn, "missing_speech_start");
      }
      if (turnId) this._bindServerTurnId(turn, turnId);
    }
    this.lastBoundSpeechTurnKey = turn.turnKey;
    if (this.lastVadSpeechStart?.turnKey === turn.turnKey) {
      this.lastVadSpeechStart = null;
    }
    return this._appendTurnEvent(turn, {
      eventName,
      turnId,
      backendMonotonicMs: env?.ts_ms ?? null,
      component: "backend_vad",
      stage: "vad_endpoint",
      source: "ws_control",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: {
        speech_duration_ms: payload.speech_duration_ms,
        silence_duration_ms: payload.silence_duration_ms,
        vad_endpoint_ms: payload.vad_endpoint_ms,
      },
    });
  }

  /**
   * M27-ARCH-H2: transcript.* events NEVER bind turnKeyByGeneration (pre-handoff stt_gen hazard).
   * M27-ARCH-R2-M2: consumes pendingInputEndTurnKey so VAD-disabled push-to-talk stays unified.
   */
  recordSttEvent(kind, env, epoch = this.connectionEpoch, { vadEnabled = true } = {}) {
    if (this.disposed) return null;
    const turnId = env?.turn_id || null;
    const payload = env?.payload || {};
    let turn = turnId ? this._lookupTurnByServerTurn(epoch, turnId) : null;
    if (!turn) {
      turn = this._consumeUnboundCaptureTurn();
      if (!turn) {
        turn = this._createTurn({ turnKind: "speech", connectionEpoch: epoch, turnId });
        if (vadEnabled) {
          this._addWarning(turn, "missing_speech_start");
        }
      } else if (!vadEnabled) {
        this._addWarning(turn, "vad_disabled_passthrough");
      }
      if (turnId) this._bindServerTurnId(turn, turnId);
    }
    this.lastBoundSpeechTurnKey = turn.turnKey;

    if (kind === "partial") {
      turn.counters.partialCount += 1;
      if (turn.byName["stt.first_partial"]) return null;
      return this._appendTurnEvent(turn, {
        eventName: "stt.first_partial",
        turnId,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_stt",
        stage: "stt_first_partial",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          provider: payload.provider,
          latency_ms: payload.latency_ms,
        },
      });
    }

    if (this.lastVadSpeechStart?.turnKey === turn.turnKey) {
      this.lastVadSpeechStart = null;
    }

    return this._appendTurnEvent(turn, {
      eventName: "stt.final",
      turnId,
      backendMonotonicMs: env?.ts_ms ?? null,
      component: "backend_stt",
      stage: "stt_final",
      source: "ws_control",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: {
        provider: payload.provider,
        stt_ms: payload.stt_ms,
        duration_seconds: payload.duration_seconds,
        is_valid: payload.is_valid,
        failure_reason: payload.failure_reason,
      },
    });
  }

  _resolveResponseTurn(env, epoch, { allowAllocate = true, note = null } = {}) {
    const turnId = env?.turn_id || null;
    const genId = Number.isInteger(env?.generation_id) && env.generation_id > 0 ? env.generation_id : 0;
    let turn = turnId ? this._lookupTurnByServerTurn(epoch, turnId) : null;
    if (!turn && genId > 0) {
      turn = this._lookupTurnByGen(epoch, genId);
    }
    if (!turn && allowAllocate) {
      turn = this._createTurn({ turnKind: "speech", connectionEpoch: epoch, turnId, generationId: genId });
      if (note) this._addWarning(turn, note);
    }
    if (turn) {
      if (turnId) this._bindServerTurnId(turn, turnId);
      if (genId > 0) this._bindGeneration(turn, genId);
      if (env?.response_id && !turn.responseId) turn.responseId = env.response_id;
    }
    return turn;
  }

  recordResponseEvent(eventName, env, epoch = this.connectionEpoch, { ttsStreamingEnabled = true } = {}) {
    if (this.disposed) return null;
    const payload = env?.payload || {};
    const turn = this._resolveResponseTurn(env, epoch);
    if (!turn) return null;

    if (eventName === "turn.agent_result") {
      if (this.lastBoundSpeechTurnKey === turn.turnKey) {
        this.lastBoundSpeechTurnKey = null;
      }
      if (this.lastVadSpeechStart?.turnKey === turn.turnKey) {
        this.lastVadSpeechStart = null;
      }
      return this._appendTurnEvent(turn, {
        eventName,
        turnId: env?.turn_id || null,
        responseId: env?.response_id || null,
        generationId: env?.generation_id || 0,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_agent",
        stage: "agent_processing",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          response_mode_effective: payload.response_mode_effective,
          status: payload.status,
          session_ended: payload.session_ended,
        },
      });
    }

    if (eventName === "llm.response_start") {
      return this._appendTurnEvent(turn, {
        eventName,
        turnId: env?.turn_id || null,
        responseId: env?.response_id || null,
        generationId: env?.generation_id || 0,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_llm",
        stage: "llm_generation",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          mode: payload.mode,
          provider: payload.provider,
        },
      });
    }

    if (eventName === "llm.first_token") {
      turn.counters.tokenCount += 1;
      if (turn.byName["llm.first_token"]) return null;
      return this._appendTurnEvent(turn, {
        eventName,
        turnId: env?.turn_id || null,
        responseId: env?.response_id || null,
        generationId: env?.generation_id || 0,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_llm",
        stage: "llm_generation",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          token_index: payload.index,
        },
      });
    }

    if (eventName === "llm.response_end") {
      const ev = this._appendTurnEvent(turn, {
        eventName,
        turnId: env?.turn_id || null,
        responseId: env?.response_id || null,
        generationId: env?.generation_id || 0,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_llm",
        stage: "llm_generation",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          provider: payload.provider,
          ttft_ms: payload.ttft_ms,
          total_ms: payload.total_ms,
          grounded: payload.grounded,
          fallback_used: payload.fallback_used,
          fallback_reason: payload.fallback_reason,
          finish_reason: payload.finish_reason,
        },
      });
      if (!ttsStreamingEnabled) {
        this._setOutcomeIfOpen(turn, "fallback_text_only");
      }
      return ev;
    }

    if (eventName === "tts.audio_start") {
      return this._appendTurnEvent(turn, {
        eventName,
        turnId: env?.turn_id || null,
        responseId: env?.response_id || null,
        generationId: env?.generation_id || 0,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_tts",
        stage: "tts_synthesis",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          provider: payload.provider,
          codec: payload.codec,
          sample_rate: payload.sample_rate,
          source_mode: payload.source_mode,
        },
      });
    }

    if (eventName === "tts.audio_end") {
      const ev = this._appendTurnEvent(turn, {
        eventName,
        turnId: env?.turn_id || null,
        responseId: env?.response_id || null,
        generationId: env?.generation_id || 0,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_tts",
        stage: "tts_synthesis",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: {
          provider: payload.provider,
          codec: payload.codec,
          total_bytes: payload.total_bytes,
          chunks_sent: payload.chunks_sent,
          ttfb_ms: payload.ttfb_ms,
          total_ms: payload.total_ms,
          tts_fallback: payload.tts_fallback,
          audio_duration_ms: payload.audio_duration_ms,
          finish_reason: payload.finish_reason,
          fallback_reason: payload.fallback_reason,
        },
      });
      // M27-ARCH-M5: Case B (tts_fallback && truncated && chunks_sent > 0) -> completed_truncated
      if (payload.finish_reason === "fallback" || payload.chunks_sent === 0) {
        this._setOutcomeIfOpen(turn, "fallback_text_only");
      } else if (payload.finish_reason === "truncated") {
        if (turn.outcome === "open" || turn.outcome === "completed") {
          turn.outcome = "completed_truncated";
        }
      }
      return ev;
    }

    return null;
  }

  recordServerWaterfall(env, epoch = this.connectionEpoch) {
    if (this.disposed) return null;
    const flat = flattenServerWaterfallPayload(env?.payload);
    const turn = this._resolveResponseTurn(env, epoch);
    if (!turn) return null;
    return this._appendTurnEvent(turn, {
      eventName: "metrics.turn_waterfall",
      turnId: env?.turn_id || null,
      responseId: env?.response_id || null,
      generationId: env?.generation_id || 0,
      backendMonotonicMs: env?.ts_ms ?? null,
      component: "backend_session",
      stage: "server_waterfall",
      source: "server_payload",
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.MEASURED,
      metadata: flat,
    });
  }

  recordBinaryAudioChunk(frame, epoch = this.connectionEpoch, { flagFirstAudioChunk = false } = {}) {
    if (this.disposed || !frame) return null;
    const genId = frame.generationId;
    let turn = this._lookupTurnByGen(epoch, genId);
    if (!turn) {
      turn = this._createTurn({ turnKind: "speech", connectionEpoch: epoch, generationId: genId });
      this._bindGeneration(turn, genId);
      this._addWarning(turn, "orphan_binary_gen");
    }
    const byteLength = frame.payload?.byteLength || 0;
    turn.counters.audioChunks += 1;
    turn.counters.audioBytes += byteLength;
    if (turn.byName["tts.first_chunk_received"]) return null;
    return this._appendTurnEvent(turn, {
      eventName: "tts.first_chunk_received",
      generationId: genId,
      backendMonotonicMs: typeof frame.tsMs === "number" ? frame.tsMs : null,
      component: "frontend_player",
      stage: "frontend_audio_startup",
      source: "ws_binary",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: {
        packet_index: frame.seq,
        total_bytes: byteLength,
        flag_first_audio_chunk: Boolean(flagFirstAudioChunk),
      },
    });
  }

  recordPlaybackEvent(eventName, generationId, epoch = this.connectionEpoch, { source = "audio_callback", metadata = {} } = {}) {
    if (this.disposed) return null;
    const turn = this._lookupTurnByGen(epoch, generationId);
    if (!turn) return null;

    if (eventName === "playback.first_audio_played" && this.lastBoundSpeechTurnKey === turn.turnKey) {
      this.lastBoundSpeechTurnKey = null;
    }

    const ev = this._appendTurnEvent(turn, {
      eventName,
      generationId,
      component: "frontend_player",
      stage: eventName === "playback.stopped" ? "interrupt" : "playback_render",
      source,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata,
    });

    if (eventName === "playback.ended" || eventName === "playback.mp3_finished") {
      // M27-ARCH-R2-L3: preserve completed_truncated (never overwrite back to completed).
      const r = metadata?.reason;
      if (r === "decode_error" || r === "start_failed" || r === "empty" || r === "decode_unavailable") {
        this._setOutcomeIfOpen(turn, "failed");
      } else {
        this._setOutcomeIfOpen(turn, "completed");
      }
      if (this.lastVadSpeechStart?.turnKey === turn.turnKey) this.lastVadSpeechStart = null;
    } else if (eventName === "playback.eos_noop") {
      this._setOutcomeIfOpen(turn, "fallback_text_only");
      if (this.lastVadSpeechStart?.turnKey === turn.turnKey) this.lastVadSpeechStart = null;
    } else if (eventName === "playback.stopped") {
      this._setOutcomeIfOpen(turn, "interrupted");
      if (this.lastVadSpeechStart?.turnKey === turn.turnKey) this.lastVadSpeechStart = null;
    }
    return ev;
  }

  recordUserStop(generationId, epoch = this.connectionEpoch) {
    if (this.disposed) return null;
    const turn = this._lookupTurnByGen(epoch, generationId);
    if (!turn) {
      return this._appendSessionEvent({
        eventName: "user.stop_requested",
        connectionEpoch: epoch,
        component: "frontend_session",
        stage: "interrupt",
        source: "local_hook",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: { reason: "user_stop" },
      });
    }
    return this._appendTurnEvent(turn, {
      eventName: "user.stop_requested",
      generationId,
      component: "frontend_session",
      stage: "interrupt",
      source: "local_hook",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { reason: "user_stop" },
    });
  }

  recordResponseInterrupted(env, epoch = this.connectionEpoch) {
    if (this.disposed) return null;
    const payload = env?.payload || {};
    const cancelledGen = payload.cancelled_generation_id;
    const turn =
      Number.isInteger(cancelledGen) && cancelledGen > 0
        ? this._lookupTurnByGen(epoch, cancelledGen)
        : null;
    const meta = {
      reason: payload.reason,
      trigger_source: payload.trigger_source,
      cancelled_at_stage: payload.cancelled_at_stage,
      purged_downlink_items: payload.purged_downlink_items,
      cancel_propagation_ms: payload.cancel_propagation_ms,
    };
    if (!turn) {
      return this._appendSessionEvent({
        eventName: "response.interrupted",
        connectionEpoch: epoch,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_session",
        stage: "interrupt",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: meta,
      });
    }
    const ev = this._appendTurnEvent(turn, {
      eventName: "response.interrupted",
      generationId: cancelledGen,
      backendMonotonicMs: env?.ts_ms ?? null,
      component: "backend_session",
      stage: "interrupt",
      source: "ws_control",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: meta,
    });
    const wasOpen = turn.outcome === "open";
    const truncatedStillPlaying =
      turn.outcome === "completed_truncated" &&
      !turn.byName?.["playback.ended"] &&
      !turn.byName?.["playback.mp3_finished"] &&
      !turn.byName?.["playback.stopped"];
    const canAttributeBargeIn = wasOpen || truncatedStillPlaying;
    // M27-ARCH-M5: never flip an already-completed (or completed_truncated) turn.
    this._setOutcomeIfOpen(turn, "interrupted");
    if (canAttributeBargeIn && payload.trigger_source === "vad_barge_in") {
      const candidate = this.lastVadSpeechStart;
      const ownStart = turn.byName?.["vad.speech_start"]?.backendMonotonicMs;
      const interruptTs =
        typeof env?.ts_ms === "number" && Number.isFinite(env.ts_ms) && env.ts_ms >= 0 && env.ts_ms < UINT32_MOD
          ? env.ts_ms
          : null;
      const isFreshCandidate =
        candidate &&
        candidate.epoch === epoch &&
        candidate.turnKey !== turn.turnKey &&
        (typeof ownStart !== "number" || signedMod32Delta(candidate.backendMonotonicMs - ownStart) > 0) &&
        interruptTs !== null &&
        Math.abs(signedMod32Delta(interruptTs - candidate.backendMonotonicMs)) <= 10000;
      if (isFreshCandidate) {
        if (turn.bargeInVadStartBackendMs === null) {
          turn.bargeInVadStartBackendMs = candidate.backendMonotonicMs;
        }
        this.lastVadSpeechStart = null;
        this.pendingBargeInInterruptedTurnKey = null;
      } else if (interruptTs !== null) {
        this.pendingBargeInInterruptedTurnKey = turn.turnKey;
      } else {
        this.pendingBargeInInterruptedTurnKey = null;
      }
    }
    return ev;
  }

  recordTurnSuperseded(env, epoch = this.connectionEpoch) {
    if (this.disposed) return null;
    const payload = env?.payload || {};
    const discardedTurnId = payload.discarded_turn_id;
    const turn =
      typeof discardedTurnId === "string" && discardedTurnId
        ? this._lookupTurnByServerTurn(epoch, discardedTurnId)
        : null;
    const meta = {
      discarded_turn_id: discardedTurnId,
      reason: payload.reason,
    };
    if (!turn) {
      return this._appendSessionEvent({
        eventName: "turn.superseded",
        connectionEpoch: epoch,
        backendMonotonicMs: env?.ts_ms ?? null,
        component: "backend_session",
        stage: "interrupt",
        source: "ws_control",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: meta,
      });
    }
    const ev = this._appendTurnEvent(turn, {
      eventName: "turn.superseded",
      turnId: discardedTurnId,
      backendMonotonicMs: env?.ts_ms ?? null,
      component: "backend_session",
      stage: "interrupt",
      source: "ws_control",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: meta,
    });
    this._setOutcomeIfOpen(turn, "superseded");
    if (this.lastVadSpeechStart?.turnKey === turn.turnKey) this.lastVadSpeechStart = null;
    if (this.pendingBargeInInterruptedTurnKey === turn.turnKey) {
      this.pendingBargeInInterruptedTurnKey = null;
    }
    return ev;
  }

  recordTruncation(generationId, kind, epoch = this.connectionEpoch) {
    if (this.disposed) return null;
    const turn = this._lookupTurnByGen(epoch, generationId);
    if (!turn) return null;
    const ev = this._appendTurnEvent(turn, {
      eventName: "audio.truncated",
      generationId,
      component: "frontend_player",
      stage: "playback_render",
      source: "audio_callback",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { kind },
    });
    if (turn.outcome === "open" || turn.outcome === "completed") {
      turn.outcome = "completed_truncated";
    }
    return ev;
  }

  recordAudioError(errorCode) {
    if (this.disposed) return null;
    return this._appendSessionEvent({
      eventName: "audio.error",
      connectionEpoch: this.connectionEpoch,
      component: "frontend_player",
      stage: "error",
      source: "audio_callback",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { error_code: errorCode },
    });
  }

  // --- REST OTP lifecycle (isolated inFlightOtpTurnKey vs playingOtpTurnKey) ---

  recordOtpRequestStarted(kind) {
    if (this.disposed) return null;
    const turn = this._createTurn({ turnKind: "rest_otp", connectionEpoch: this.connectionEpoch });
    this.inFlightOtpTurnKey = turn.turnKey;
    return this._appendTurnEvent(turn, {
      eventName: "otp.request_started",
      component: "frontend_otp",
      stage: "otp_roundtrip",
      source: "rest_api",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { kind, is_rest_otp: true },
    });
  }

  recordOtpResponseReceived(turnPayload) {
    if (this.disposed || !this.inFlightOtpTurnKey) return null;
    const turn = this.turnByKey.get(this.inFlightOtpTurnKey);
    if (!turn) return null;
    return this._appendTurnEvent(turn, {
      eventName: "otp.response_received",
      component: "frontend_otp",
      stage: "otp_roundtrip",
      source: "rest_api",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: {
        status: turnPayload?.status,
        tts_fallback: Boolean(turnPayload?.tts_fallback),
        session_ended: Boolean(turnPayload?.session_ended),
        total_ms: turnPayload?.latency_ms?.total_ms,
        is_rest_otp: true,
      },
    });
  }

  recordOtpRequestFailed({ httpStatus = null, errorCode = "request_failed" } = {}) {
    if (this.disposed || !this.inFlightOtpTurnKey) return null;
    const turn = this.turnByKey.get(this.inFlightOtpTurnKey);
    this.inFlightOtpTurnKey = null;
    if (!turn) return null;
    const ev = this._appendTurnEvent(turn, {
      eventName: "otp.request_failed",
      component: "frontend_otp",
      stage: "otp_roundtrip",
      source: "rest_api",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: {
        http_status: httpStatus,
        error_code: errorCode,
        is_rest_otp: true,
      },
    });
    turn.outcome = "failed";
    return ev;
  }

  finalizeInFlightOtpWithoutAudio({ ttsFallback = false } = {}) {
    if (this.disposed || !this.inFlightOtpTurnKey) return;
    const turn = this.turnByKey.get(this.inFlightOtpTurnKey);
    this.inFlightOtpTurnKey = null;
    if (!turn) return;
    if (ttsFallback) {
      this._appendTurnEvent(turn, {
        eventName: "otp.audio_play_skipped",
        component: "frontend_otp",
        stage: "otp_audio_startup",
        source: "local_hook",
        clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
        metadata: { note: "text_only_fallback", is_rest_otp: true },
      });
      this._setOutcomeIfOpen(turn, "fallback_text_only");
    } else {
      this._setOutcomeIfOpen(turn, "completed");
    }
  }

  closePlayingOtpStopped(reason = "user_stop") {
    if (this.disposed || !this.playingOtpTurnKey) return null;
    const turn = this.turnByKey.get(this.playingOtpTurnKey);
    this.playingOtpTurnKey = null;
    if (!turn) return null;
    const ev = this._appendTurnEvent(turn, {
      eventName: "otp.audio_stopped",
      component: "frontend_otp",
      stage: "otp_playback",
      source: "local_hook",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { reason, is_rest_otp: true },
    });
    this._setOutcomeIfOpen(turn, "interrupted");
    return ev;
  }

  recordOtpAudioPlayStarted() {
    if (this.disposed) return null;
    // Close any prior playing OTP turn preempted synchronously by OTP #2.
    if (this.playingOtpTurnKey && this.playingOtpTurnKey !== this.inFlightOtpTurnKey) {
      this.closePlayingOtpStopped("preempted_by_otp");
    }
    if (!this.inFlightOtpTurnKey) return null;
    const turn = this.turnByKey.get(this.inFlightOtpTurnKey);
    this.playingOtpTurnKey = this.inFlightOtpTurnKey;
    this.inFlightOtpTurnKey = null;
    if (!turn) return null;
    return this._appendTurnEvent(turn, {
      eventName: "otp.audio_play_started",
      component: "frontend_otp",
      stage: "otp_audio_startup",
      source: "audio_callback",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { is_rest_otp: true },
    });
  }

  recordOtpAudioPlaySkipped(reason = "player_returned_false") {
    if (this.disposed || !this.inFlightOtpTurnKey) return null;
    const turn = this.turnByKey.get(this.inFlightOtpTurnKey);
    this.inFlightOtpTurnKey = null;
    if (!turn) return null;
    const ev = this._appendTurnEvent(turn, {
      eventName: "otp.audio_play_skipped",
      component: "frontend_otp",
      stage: "otp_audio_startup",
      source: "audio_callback",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { reason, is_rest_otp: true },
    });
    this._setOutcomeIfOpen(turn, reason === "start_failed" ? "failed" : "fallback_text_only");
    return ev;
  }

  recordOtpMp3Finished({ played = false, reason = null, durationMs = null } = {}, isStillPlayingRestOtp = false) {
    if (this.disposed) return null;
    if (!played) {
      // M27-ARCH-R2-M1: OTP #1 was stopped silently at streamingAudioPlayer.js:827 before OTP #2 start() threw.
      if (this.playingOtpTurnKey && !isStillPlayingRestOtp) {
        this.closePlayingOtpStopped("preempted_by_otp");
      }
      if (this.inFlightOtpTurnKey) {
        return this.recordOtpAudioPlaySkipped(reason || "start_failed");
      }
      if (this.playingOtpTurnKey) {
        const turn = this.turnByKey.get(this.playingOtpTurnKey);
        this.playingOtpTurnKey = null;
        if (!turn) return null;
        const ev = this._appendTurnEvent(turn, {
          eventName: "otp.audio_play_skipped",
          component: "frontend_otp",
          stage: "otp_audio_startup",
          source: "audio_callback",
          clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
          metadata: { reason: reason || "unknown", is_rest_otp: true },
        });
        this._setOutcomeIfOpen(turn, "failed");
        return ev;
      }
      return null;
    }

    if (!this.playingOtpTurnKey) return null;
    const turn = this.turnByKey.get(this.playingOtpTurnKey);
    this.playingOtpTurnKey = null;
    if (!turn) return null;
    const ev = this._appendTurnEvent(turn, {
      eventName: "otp.audio_ended",
      component: "frontend_otp",
      stage: "otp_playback",
      source: "audio_callback",
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      metadata: { duration_ms: durationMs, is_rest_otp: true },
    });
    this._setOutcomeIfOpen(turn, "completed");
    return ev;
  }

  finalizeOpenTurns(reason = "session_ended") {
    for (const turn of this.turnByKey.values()) {
      if (turn.outcome === "open") {
        turn.outcome = "incomplete";
        this._addWarning(turn, `turn_truncated_by_${reason}`);
      }
    }
    this.activeCaptureTurnKey = null;
    this.pendingInputEndTurnKey = null;
    this.lastBoundSpeechTurnKey = null;
    this.inFlightOtpTurnKey = null;
    this.playingOtpTurnKey = null;
    this.lastVadSpeechStart = null;
    this.pendingBargeInInterruptedTurnKey = null;
  }

  getTurnWaterfall(turnKey) {
    const turn = this.turnByKey.get(turnKey);
    if (!turn) return null;
    return buildTurnWaterfall(turn, this.calibration);
  }

  getSnapshot() {
    const turns = this.turnOrder
      .map((key) => this.turnByKey.get(key))
      .filter(Boolean)
      .map((turn) => buildTurnWaterfall(turn, this.calibration));
    const latestTurn = turns.length > 0 ? turns[turns.length - 1] : null;
    return {
      sessionId: this.sessionId,
      connectionEpoch: this.connectionEpoch,
      sessionSummary: buildSessionSummary(this.sessionEvents, this.calibration, this.connectionEpoch),
      latestTurn,
      turns,
      counters: { ...this.sessionCounters },
    };
  }

  getReport() {
    return {
      ...this.getSnapshot(),
      sessionEvents: this.sessionEvents.slice(),
      rawTurnEvents: Object.fromEntries(
        this.turnOrder
          .map((key) => this.turnByKey.get(key))
          .filter(Boolean)
          .map((turn) => [turn.turnKey, turn.events.slice()])
      ),
    };
  }

  dispose() {
    this.disposed = true;
    this.sessionEvents = [];
    this.turnByKey.clear();
    this.turnOrder = [];
    this.turnKeyByServerTurnId.clear();
    this.turnKeyByGeneration.clear();
    this.activeCaptureTurnKey = null;
    this.pendingInputEndTurnKey = null;
    this.lastBoundSpeechTurnKey = null;
    this.inFlightOtpTurnKey = null;
    this.playingOtpTurnKey = null;
    this.lastVadSpeechStart = null;
    this.pendingBargeInInterruptedTurnKey = null;
    this.clearCalibration();
  }
}
