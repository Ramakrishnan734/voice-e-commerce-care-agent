/**
 * VoiceCare v2 — Milestone 27 Latency Waterfall Schema, Privacy Allowlist,
 * and Clock-Safe Duration Primitives.
 *
 * Pure JS, zero DOM/React/external dependencies.
 * Normative reference: docs/milestones/27-latency-waterfall-architecture.md (Rev 4).
 */

export const UINT32_MOD = 0x100000000;
export const UINT32_HALF = 0x80000000;

export const MAX_TURNS_RETAINED = 20;
export const MAX_NORMAL_EVENTS_PER_TURN = 56;
export const MAX_EVENTS_PER_TURN = 64;
export const MAX_SESSION_EVENTS = 64;
export const MAX_WARNINGS_PER_TURN = 32;
export const MAX_HEARTBEAT_RTT_MS = 60000;

export const CLOCK_DOMAINS = Object.freeze({
  FRONTEND_MONOTONIC: "frontend_monotonic",
  BACKEND_MONOTONIC: "backend_monotonic",
  BACKEND_REPORTED: "backend_reported",
  CROSS_DOMAIN_ESTIMATED: "cross_domain_estimated",
});

export const MEASUREMENT_STATUS = Object.freeze({
  MEASURED: "measured",
  DERIVED: "derived",
  ESTIMATED: "estimated",
  UNAVAILABLE: "unavailable",
  INVALID: "invalid",
});

export const LATENCY_COMPONENTS = new Set([
  "frontend_session",
  "frontend_ws",
  "frontend_capture",
  "frontend_player",
  "frontend_otp",
  "backend_vad",
  "backend_stt",
  "backend_agent",
  "backend_llm",
  "backend_tts",
  "backend_session",
]);

export const LATENCY_SOURCES = new Set([
  "local_hook",
  "ws_control",
  "ws_binary",
  "rest_api",
  "audio_callback",
  "server_payload",
]);

export const LATENCY_EVENT_NAMES = new Set([
  // Session & WebSocket
  "session.start_requested",
  "session.created",
  "session.create_failed",
  "ws.connect_started",
  "ws.open",
  "ws.session_start_sent",
  "ws.session_ready",
  "ws.pong",
  "ws.reconnect_scheduled",
  "ws.protocol_error",
  "ws.close",
  "session.ended",
  "session.error",
  // Capture / Input
  "capture.start_requested",
  "capture.ready",
  "capture.first_frame_sent",
  "capture.start_flush",
  "capture.flush_completed",
  "capture.input_end_sent",
  "capture.cancelled",
  "capture.ended",
  // VAD / STT
  "vad.speech_start",
  "vad.speech_end",
  "stt.first_partial",
  "stt.final",
  // Agent / LLM
  "turn.agent_result",
  "llm.response_start",
  "llm.first_token",
  "llm.response_end",
  // TTS / Downlink
  "tts.audio_start",
  "tts.first_chunk_received",
  "tts.audio_end",
  "metrics.turn_waterfall",
  // Playback
  "playback.first_audio_played",
  "playback.stopped",
  "playback.eos_noop",
  "playback.mp3_finished",
  "playback.ended",
  // Interruption / Control
  "user.stop_requested",
  "response.interrupted",
  "turn.superseded",
  "audio.truncated",
  "audio.error",
  // REST OTP
  "otp.request_started",
  "otp.response_received",
  "otp.request_failed",
  "otp.audio_play_started",
  "otp.audio_play_skipped",
  "otp.audio_ended",
  "otp.audio_stopped",
]);

export const TERMINAL_EVENT_NAMES = new Set([
  "playback.ended",
  "playback.stopped",
  "playback.mp3_finished",
  "playback.eos_noop",
  "response.interrupted",
  "turn.superseded",
  "llm.response_end",
  "tts.audio_end",
  "session.error",
  "audio.error",
  "capture.cancelled",
  "capture.ended",
  "otp.audio_ended",
  "otp.audio_stopped",
  "otp.request_failed",
  "otp.audio_play_skipped",
]);

export const SINGLETON_EVENT_NAMES = new Set([
  "vad.speech_start",
  "vad.speech_end",
  "stt.first_partial",
  "stt.final",
  "turn.agent_result",
  "llm.response_start",
  "llm.first_token",
  "llm.response_end",
  "tts.audio_start",
  "tts.first_chunk_received",
  "tts.audio_end",
  "playback.first_audio_played",
  "playback.ended",
  "otp.request_started",
  "otp.response_received",
  "otp.audio_play_started",
]);

export const BOTTLENECK_CANDIDATE_STAGE_IDS = new Set([
  "capture_flush_wait",
  "stt_final",
  "llm_route",
  "db_agent",
  "agent_processing",
  "llm_ttft",
  "sentence_buffer",
  "tts_ttfb",
  "frontend_audio_startup",
  "otp_roundtrip",
  "otp_audio_startup",
]);

const PROVIDER_RE = /^(groq|groq_whisper|sarvam|smallest|elevenlabs|openai_compatible|openai|gemini|mock|deterministic|unknown|none)$/;
const TOKEN_CODE_RE = /^[a-zA-Z0-9_.:-]{1,64}$/;
const TURN_ID_TOKEN_RE = /^[a-zA-Z0-9_-]{1,64}$/;

const ENUM_ALLOWLISTS = {
  mode: new Set(["llm_stream", "deterministic", "clause_stream", "single_shot", "unknown"]),
  response_mode_effective: new Set(["llm_stream", "deterministic", "clause_stream", "single_shot", "unknown"]),
  source_mode: new Set(["llm_stream", "deterministic", "clause_stream", "single_shot", "unknown"]),
  codec: new Set(["pcm_s16le_16k", "pcm_s16le_24k", "pcm_s16le_8k", "mp3", "none"]),
  finish_reason: new Set(["completed", "truncated", "fallback", "stop", "length", "cancelled", "unknown"]),
  cancelled_at_stage: new Set(["llm", "tts", "playback", "idle", "draining", "closed", "unknown"]),
  trigger_source: new Set(["vad_barge_in", "client_cancel", "new_turn", "otp_submitted", "unknown"]),
  status: new Set([
    "success",
    "not_found",
    "needs_input",
    "requires_auth",
    "otp_required",
    "business_rule_violation",
    "error",
    "ended",
    "unclear_audio",
    "stt_error",
    "unknown",
  ]),
  reason: new Set([
    "user_stop",
    "barge_in",
    "otp_submit",
    "otp_submitted",
    "new_turn",
    "response_interrupted",
    "user_hangup",
    "navigate_away",
    "goodbye",
    "manual_stop",
    "mute",
    "eos",
    "cancel",
    "implicit_advance",
    "version_conflict_auth_transition",
    "version_conflict_stale_turn",
    "session_ended",
    "cancelled",
    "preempted_by_ws",
    "preempted_by_otp",
    "player_returned_false",
    "start_failed",
    "empty",
    "decode_unavailable",
    "decode_error",
    "idle_timeout",
    "unknown",
  ]),
  kind: new Set([
    "speech",
    "rest_otp",
    "verify",
    "resend",
    "pcm_queue_overflow",
    "mp3_buffer_overflow",
    "mp3_buffer_stopped_sync",
    "unknown",
  ]),
  note: new Set([
    "mp3_buffer_stopped_sync",
    "uint32_wrap_adjusted",
    "no_heartbeat_sync_in_epoch",
    "implicit_advance",
    "vad_disabled_passthrough",
    "orphan_binary_gen",
    "text_only_fallback",
  ]),
};
ENUM_ALLOWLISTS.cancel_reason = ENUM_ALLOWLISTS.reason;

const PROVIDER_KEYS = new Set(["provider", "stt_provider", "llm_provider", "tts_provider"]);
const TOKEN_CODE_KEYS = new Set(["error_code", "failure_reason", "fallback_reason"]);
const BOOLEAN_KEYS = new Set([
  "fallback_used",
  "tts_fallback",
  "tts_streaming",
  "vad_enabled",
  "barge_in_enabled",
  "is_valid",
  "recoverable",
  "retryable",
  "is_reconnect",
  "session_ended",
  "overflowed",
  "acked",
  "is_rest_otp",
  "flag_first_audio_chunk",
  "ramp_completed",
  "grounded",
]);
const NUMERIC_KEYS = new Set([
  "sample_rate",
  "channels",
  "close_code",
  "attempt",
  "delay_ms",
  "chunks_sent",
  "total_bytes",
  "frame_seq",
  "packet_index",
  "token_index",
  "played_ms",
  "duration_ms",
  "duration_seconds",
  "speech_duration_ms",
  "silence_duration_ms",
  "vad_onset_ms",
  "vad_endpoint_ms",
  "stt_ms",
  "latency_ms",
  "ttft_ms",
  "ttfb_ms",
  "total_ms",
  "audio_duration_ms",
  "cancel_propagation_ms",
  "purged_downlink_items",
  "rtt_ms",
  "server_offset_ms",
  "base_latency_ms",
  "output_latency_ms",
  "underrun_count",
  "stale_dropped_chunks",
  "probability",
  "http_status",
  "e2e_server_ttfa_ms",
  "llm_route_ms",
  "db_agent_ms",
  "sentence_buffer_ms",
  "barge_in_ms",
  "stt_first_partial_ms",
  "stt_final_ms",
  "llm_ttft_ms",
  "tts_ttfb_ms",
]);

const WATERFALL_STAGE_MS_KEYS = [
  "vad_endpoint_ms",
  "stt_first_partial_ms",
  "stt_final_ms",
  "llm_route_ms",
  "db_agent_ms",
  "llm_ttft_ms",
  "sentence_buffer_ms",
  "tts_ttfb_ms",
  "e2e_server_ttfa_ms",
];

export function round2(value) {
  return Math.round(value * 100) / 100;
}

/**
 * Signed modular difference mapped into [-2^31, 2^31).
 * Handles float/half-ms values cleanly across 32-bit unsigned wraps.
 */
export function signedMod32Delta(delta) {
  if (typeof delta !== "number" || !Number.isFinite(delta)) return null;
  return ((((delta + UINT32_HALF) % UINT32_MOD) + UINT32_MOD) % UINT32_MOD) - UINT32_HALF;
}

/**
 * Strict metadata privacy allowlist: drops every unknown key, non-primitive,
 * invalid enum, free-text string, and non-finite number.
 */
export function sanitizeLatencyMetadata(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return {};
  }
  const clean = {};
  for (const [key, value] of Object.entries(raw)) {
    if (value === undefined) continue;
    if (value === null) {
      if (
        BOOLEAN_KEYS.has(key) ||
        NUMERIC_KEYS.has(key) ||
        PROVIDER_KEYS.has(key) ||
        TOKEN_CODE_KEYS.has(key) ||
        key === "discarded_turn_id" ||
        Object.prototype.hasOwnProperty.call(ENUM_ALLOWLISTS, key)
      ) {
        clean[key] = null;
      }
      continue;
    }
    if (BOOLEAN_KEYS.has(key)) {
      if (typeof value === "boolean") clean[key] = value;
      continue;
    }
    if (NUMERIC_KEYS.has(key)) {
      if (typeof value === "number" && Number.isFinite(value)) {
        clean[key] = round2(value);
      }
      continue;
    }
    if (typeof value !== "string") continue;
    const trimmed = value.trim();
    if (!trimmed) continue;

    if (PROVIDER_KEYS.has(key)) {
      const lower = trimmed.toLowerCase();
      if (PROVIDER_RE.test(lower)) clean[key] = lower;
      continue;
    }
    if (TOKEN_CODE_KEYS.has(key)) {
      if (TOKEN_CODE_RE.test(trimmed)) clean[key] = trimmed;
      continue;
    }
    if (key === "discarded_turn_id") {
      if (TURN_ID_TOKEN_RE.test(trimmed)) clean[key] = trimmed;
      continue;
    }
    if (Object.prototype.hasOwnProperty.call(ENUM_ALLOWLISTS, key)) {
      const normalized = trimmed.toLowerCase();
      if (ENUM_ALLOWLISTS[key].has(normalized)) {
        clean[key] = normalized;
      } else if (key === "reason" || key === "cancel_reason") {
        clean[key] = "unknown";
      }
    }
  }
  return clean;
}

/**
 * Flatten optional nested backend metrics.turn_waterfall payload defensively
 * before applying sanitizeLatencyMetadata().
 */
export function flattenServerWaterfallPayload(payload) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return {};
  }
  const flat = {};
  if (typeof payload.mode === "string") flat.mode = payload.mode;
  if (typeof payload.barge_in_ms === "number" && Number.isFinite(payload.barge_in_ms)) {
    flat.barge_in_ms = payload.barge_in_ms;
  }
  if (payload.providers && typeof payload.providers === "object" && !Array.isArray(payload.providers)) {
    if (typeof payload.providers.stt === "string") flat.stt_provider = payload.providers.stt;
    if (typeof payload.providers.llm === "string") flat.llm_provider = payload.providers.llm;
    if (typeof payload.providers.tts === "string") flat.tts_provider = payload.providers.tts;
  }
  if (payload.stages_ms && typeof payload.stages_ms === "object" && !Array.isArray(payload.stages_ms)) {
    for (const key of WATERFALL_STAGE_MS_KEYS) {
      const val = payload.stages_ms[key];
      if (typeof val === "number" && Number.isFinite(val)) {
        flat[key] = val;
      }
    }
  }
  return sanitizeLatencyMetadata(flat);
}

/**
 * Compute a clock-safe duration between two events inside a single clock domain.
 * Never subtracts unrelated monotonic clocks or crosses backend connection epochs.
 * Never silently clamps negative durations to zero.
 */
export function computeClockSafeDuration(startEvent, endEvent, domain) {
  if (!startEvent || !endEvent) {
    return { durationMs: null, status: MEASUREMENT_STATUS.UNAVAILABLE, warning: null, wrapped: false };
  }
  if (domain !== CLOCK_DOMAINS.FRONTEND_MONOTONIC && domain !== CLOCK_DOMAINS.BACKEND_MONOTONIC) {
    return {
      durationMs: null,
      status: MEASUREMENT_STATUS.INVALID,
      warning: "invalid_clock_domain",
      wrapped: false,
    };
  }
  if (domain === CLOCK_DOMAINS.BACKEND_MONOTONIC) {
    if (
      typeof startEvent.connectionEpoch !== "number" ||
      typeof endEvent.connectionEpoch !== "number" ||
      startEvent.connectionEpoch !== endEvent.connectionEpoch
    ) {
      return {
        durationMs: null,
        status: MEASUREMENT_STATUS.INVALID,
        warning: "cross_epoch_backend_clock",
        wrapped: false,
      };
    }
  }

  const startTs =
    domain === CLOCK_DOMAINS.FRONTEND_MONOTONIC
      ? startEvent.monotonicMs
      : startEvent.backendMonotonicMs;
  const endTs =
    domain === CLOCK_DOMAINS.FRONTEND_MONOTONIC
      ? endEvent.monotonicMs
      : endEvent.backendMonotonicMs;

  if (
    typeof startTs !== "number" ||
    !Number.isFinite(startTs) ||
    startTs < 0 ||
    typeof endTs !== "number" ||
    !Number.isFinite(endTs) ||
    endTs < 0
  ) {
    return {
      durationMs: null,
      status: MEASUREMENT_STATUS.INVALID,
      warning: "invalid_timestamp",
      wrapped: false,
    };
  }

  // Enforce explicit event clock-domain compatibility when timestamps come from mixed sources.
  if (domain === CLOCK_DOMAINS.FRONTEND_MONOTONIC) {
    if (
      startEvent.clockDomain === CLOCK_DOMAINS.BACKEND_MONOTONIC ||
      endEvent.clockDomain === CLOCK_DOMAINS.BACKEND_MONOTONIC ||
      startEvent.clockDomain === CLOCK_DOMAINS.BACKEND_REPORTED ||
      endEvent.clockDomain === CLOCK_DOMAINS.BACKEND_REPORTED ||
      startEvent.clockDomain === CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED ||
      endEvent.clockDomain === CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED
    ) {
      return {
        durationMs: null,
        status: MEASUREMENT_STATUS.INVALID,
        warning: "invalid_clock_domain",
        wrapped: false,
      };
    }
  }

  let delta = endTs - startTs;
  let wrapped = false;
  if (domain === CLOCK_DOMAINS.BACKEND_MONOTONIC && delta < -UINT32_HALF) {
    delta += UINT32_MOD;
    wrapped = true;
  }

  if (delta < 0) {
    return {
      durationMs: null,
      status: MEASUREMENT_STATUS.INVALID,
      warning: "negative_duration",
      wrapped: false,
    };
  }

  return {
    durationMs: round2(delta),
    status: MEASUREMENT_STATUS.MEASURED,
    warning: null,
    wrapped,
  };
}

/**
 * Map a backend epoch-relative uint32 timestamp onto frontend performance.now()
 * using the active epoch's heartbeat pong anchor (immune to connectPerfMs resets
 * and 32-bit wraparound phase skew).
 */
export function estimateBackendToFrontendMs(backendTsMs, connectionEpoch, calibration) {
  if (
    typeof backendTsMs !== "number" ||
    !Number.isFinite(backendTsMs) ||
    backendTsMs < 0 ||
    backendTsMs >= UINT32_MOD
  ) {
    return { feMs: null, status: MEASUREMENT_STATUS.INVALID, reason: "invalid_timestamp", uncertaintyMs: null };
  }
  if (
    !calibration ||
    calibration.anchorFeMs === null ||
    calibration.anchorFeMs === undefined ||
    calibration.anchorServerTsMs === null ||
    calibration.anchorServerTsMs === undefined ||
    typeof calibration.rttMs !== "number" ||
    !Number.isFinite(calibration.rttMs) ||
    calibration.rttMs < 0 ||
    calibration.epoch !== connectionEpoch
  ) {
    return {
      feMs: null,
      status: MEASUREMENT_STATUS.UNAVAILABLE,
      reason: "no_heartbeat_sync_in_epoch",
      uncertaintyMs: null,
    };
  }
  const offset = signedMod32Delta(backendTsMs - calibration.anchorServerTsMs);
  if (offset === null) {
    return { feMs: null, status: MEASUREMENT_STATUS.INVALID, reason: "invalid_timestamp", uncertaintyMs: null };
  }
  return {
    feMs: calibration.anchorFeMs + offset,
    status: MEASUREMENT_STATUS.ESTIMATED,
    reason: null,
    uncertaintyMs: round2(calibration.rttMs / 2),
  };
}

export function buildShortSessionTag(sessionId) {
  if (typeof sessionId !== "string" || !sessionId.trim()) return "nosess";
  const cleaned = sessionId.replace(/[^a-zA-Z0-9]/g, "");
  return cleaned ? cleaned.slice(0, 8) : "nosess";
}

export function createLatencyEvent({
  eventId,
  sessionId = null,
  connectionEpoch = 0,
  turnKey = null,
  turnId = null,
  responseId = null,
  generationId = 0,
  eventName,
  wallClockMs,
  monotonicMs,
  backendMonotonicMs = null,
  component,
  stage,
  source,
  clockDomain = CLOCK_DOMAINS.FRONTEND_MONOTONIC,
  measurementStatus = MEASUREMENT_STATUS.MEASURED,
  metadata = {},
}) {
  if (!LATENCY_EVENT_NAMES.has(eventName)) {
    return null;
  }
  const safeEpoch = Number.isInteger(connectionEpoch) && connectionEpoch >= 0 ? connectionEpoch : 0;
  const safeGen = Number.isInteger(generationId) && generationId >= 0 ? generationId : 0;
  const safeComponent = LATENCY_COMPONENTS.has(component) ? component : "frontend_session";
  const safeSource = LATENCY_SOURCES.has(source) ? source : "local_hook";
  const validDomains = new Set(Object.values(CLOCK_DOMAINS));
  const safeDomain = validDomains.has(clockDomain) ? clockDomain : CLOCK_DOMAINS.FRONTEND_MONOTONIC;
  const validStatuses = new Set(Object.values(MEASUREMENT_STATUS));
  const safeStatus = validStatuses.has(measurementStatus) ? measurementStatus : MEASUREMENT_STATUS.MEASURED;
  const safeMono = typeof monotonicMs === "number" && Number.isFinite(monotonicMs) ? round2(monotonicMs) : null;
  const safeWall = typeof wallClockMs === "number" && Number.isFinite(wallClockMs) ? Math.floor(wallClockMs) : null;
  const safeBeMono =
    typeof backendMonotonicMs === "number" &&
    Number.isFinite(backendMonotonicMs) &&
    backendMonotonicMs >= 0 &&
    backendMonotonicMs < UINT32_MOD
      ? Math.floor(backendMonotonicMs)
      : null;

  const shortTag = buildShortSessionTag(sessionId);
  const traceId = `${shortTag}:e${safeEpoch}:${turnKey || "session"}`;

  return {
    eventId,
    traceId,
    sessionId: typeof sessionId === "string" && sessionId ? sessionId : null,
    connectionEpoch: safeEpoch,
    turnKey: turnKey || null,
    turnId: typeof turnId === "string" && turnId ? turnId : null,
    responseId: typeof responseId === "string" && responseId ? responseId : null,
    generationId: safeGen,
    eventName,
    wallClockMs: safeWall,
    monotonicMs: safeMono,
    backendMonotonicMs: safeBeMono,
    component: safeComponent,
    stage: typeof stage === "string" && stage ? stage : "session",
    source: safeSource,
    clockDomain: safeDomain,
    measurementStatus: safeStatus,
    metadata: sanitizeLatencyMetadata(metadata),
  };
}
