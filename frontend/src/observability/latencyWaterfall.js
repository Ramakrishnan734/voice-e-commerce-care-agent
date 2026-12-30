/**
 * VoiceCare v2 — Milestone 27 Pure-JS Waterfall Builder & Formatter.
 *
 * Computes per-turn concurrent stages (same clock domain only),
 * headline milestones, safe bottleneck attribution, session summaries,
 * and a human-readable text waterfall.
 *
 * Normative reference: docs/milestones/27-latency-waterfall-architecture.md (Rev 4).
 */

import {
  BOTTLENECK_CANDIDATE_STAGE_IDS,
  CLOCK_DOMAINS,
  MEASUREMENT_STATUS,
  computeClockSafeDuration,
  estimateBackendToFrontendMs,
  round2,
  signedMod32Delta,
} from "./latencySchema.js";

function firstEvent(turn, name) {
  return turn.byName?.[name] || null;
}

function getFeAnchor(turn) {
  const inputEnd = firstEvent(turn, "capture.input_end_sent");
  if (inputEnd && typeof inputEnd.monotonicMs === "number") {
    return { event: inputEnd, name: "capture.input_end_sent", ts: inputEnd.monotonicMs, isDownlinkExcluded: false };
  }
  const vadEnd = firstEvent(turn, "vad.speech_end");
  if (vadEnd && typeof vadEnd.monotonicMs === "number") {
    return { event: vadEnd, name: "vad.speech_end_received", ts: vadEnd.monotonicMs, isDownlinkExcluded: true };
  }
  const firstFe = (turn.events || []).find(
    (ev) => ev?.clockDomain === CLOCK_DOMAINS.FRONTEND_MONOTONIC && typeof ev.monotonicMs === "number"
  );
  if (firstFe) {
    return { event: firstFe, name: firstFe.eventName, ts: firstFe.monotonicMs, isDownlinkExcluded: false };
  }
  return null;
}

function getBeAnchor(turn) {
  const candidates = ["vad.speech_end", "stt.final", "turn.agent_result", "llm.response_start", "tts.audio_start"];
  for (const name of candidates) {
    const ev = firstEvent(turn, name);
    if (ev && typeof ev.backendMonotonicMs === "number") {
      return { event: ev, name, ts: ev.backendMonotonicMs, epoch: ev.connectionEpoch };
    }
  }
  for (const ev of turn.events || []) {
    if (typeof ev.backendMonotonicMs === "number") {
      return { event: ev, name: ev.eventName, ts: ev.backendMonotonicMs, epoch: ev.connectionEpoch };
    }
  }
  return null;
}

function makeIntervalStage({
  id,
  label,
  group,
  startEvent,
  endEvent,
  domain,
  feAnchor,
  beAnchor,
  statusOverride = null,
  note = null,
  concurrentWithHint = [],
  warnings,
}) {
  const base = {
    id,
    label,
    group,
    clockDomain: domain,
    measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
    startEvent: startEvent?.eventName || null,
    endEvent: endEvent?.eventName || null,
    startOffsetMs: null,
    endOffsetMs: null,
    durationMs: null,
    overlapsWith: [],
    concurrentWithHint,
    note,
  };
  if (!startEvent || !endEvent) {
    return base;
  }

  const calc = computeClockSafeDuration(startEvent, endEvent, domain);
  if (calc.warning) {
    warnings.add(calc.warning);
  }
  if (calc.status !== MEASUREMENT_STATUS.MEASURED || calc.durationMs === null) {
    return {
      ...base,
      measurementStatus: calc.status,
      note: calc.warning || note,
    };
  }

  let startOffsetMs = null;
  let endOffsetMs = null;
  if (domain === CLOCK_DOMAINS.FRONTEND_MONOTONIC && feAnchor) {
    startOffsetMs = round2(startEvent.monotonicMs - feAnchor.ts);
    endOffsetMs = round2(endEvent.monotonicMs - feAnchor.ts);
  } else if (
    domain === CLOCK_DOMAINS.BACKEND_MONOTONIC &&
    beAnchor &&
    startEvent.connectionEpoch === beAnchor.epoch
  ) {
    const startDelta = signedMod32Delta(startEvent.backendMonotonicMs - beAnchor.ts);
    const endDelta = signedMod32Delta(endEvent.backendMonotonicMs - beAnchor.ts);
    if (startDelta !== null && endDelta !== null) {
      startOffsetMs = round2(startDelta);
      endOffsetMs = round2(endDelta);
    }
  }

  const resolvedNote = calc.wrapped ? "uint32_wrap_adjusted" : note;
  return {
    ...base,
    measurementStatus: statusOverride || calc.status,
    startOffsetMs,
    endOffsetMs,
    durationMs: calc.durationMs,
    note: resolvedNote,
  };
}

function sanitizeNonNegativeMs(value, warnings) {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  if (value < 0) {
    warnings?.add("negative_duration");
    return null;
  }
  return round2(value);
}

function makeScalarStage({
  id,
  label,
  group,
  value,
  status = MEASUREMENT_STATUS.MEASURED,
  sourceEvent = null,
  note = null,
  concurrentWithHint = [],
  warnings = null,
}) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return {
      id,
      label,
      group,
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus:
        status === MEASUREMENT_STATUS.INVALID
          ? MEASUREMENT_STATUS.INVALID
          : MEASUREMENT_STATUS.UNAVAILABLE,
      startEvent: sourceEvent,
      endEvent: null,
      startOffsetMs: null,
      endOffsetMs: null,
      durationMs: null,
      overlapsWith: [],
      concurrentWithHint,
      note,
    };
  }
  if (value < 0) {
    warnings?.add("negative_duration");
    return {
      id,
      label,
      group,
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.INVALID,
      startEvent: sourceEvent,
      endEvent: null,
      startOffsetMs: null,
      endOffsetMs: null,
      durationMs: null,
      overlapsWith: [],
      concurrentWithHint,
      note: "negative_duration",
    };
  }
  return {
    id,
    label,
    group,
    clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
    measurementStatus: status,
    startEvent: sourceEvent,
    endEvent: null,
    startOffsetMs: null,
    endOffsetMs: null,
    durationMs: round2(value),
    overlapsWith: [],
    concurrentWithHint,
    note,
  };
}

/**
 * Compute numeric overlaps ONLY between interval stages sharing the exact same
 * clock domain. Never compares frontend_monotonic vs backend_monotonic offsets.
 */
export function computeSameDomainOverlaps(stages) {
  const intervalStages = stages.filter(
    (s) =>
      (s.clockDomain === CLOCK_DOMAINS.FRONTEND_MONOTONIC ||
        s.clockDomain === CLOCK_DOMAINS.BACKEND_MONOTONIC) &&
      typeof s.startOffsetMs === "number" &&
      typeof s.endOffsetMs === "number" &&
      s.endOffsetMs > s.startOffsetMs
  );
  for (let i = 0; i < intervalStages.length; i += 1) {
    const a = intervalStages[i];
    for (let j = i + 1; j < intervalStages.length; j += 1) {
      const b = intervalStages[j];
      if (a.clockDomain !== b.clockDomain) continue;
      if (a.startOffsetMs < b.endOffsetMs && b.startOffsetMs < a.endOffsetMs) {
        if (!a.overlapsWith.includes(b.id)) a.overlapsWith.push(b.id);
        if (!b.overlapsWith.includes(a.id)) b.overlapsWith.push(a.id);
      }
    }
  }
  return stages;
}

/**
 * Choose bottleneck strictly from BOTTLENECK_CANDIDATE_STAGE_IDS.
 * When both llm_route and db_agent are measured, exclude composite agent_processing
 * to avoid double-counting.
 */
export function selectBottleneck(stages) {
  const byId = new Map(stages.map((s) => [s.id, s]));
  const hasSplitAgent =
    byId.get("llm_route")?.measurementStatus === MEASUREMENT_STATUS.MEASURED &&
    byId.get("db_agent")?.measurementStatus === MEASUREMENT_STATUS.MEASURED;

  let best = null;
  for (const stage of stages) {
    if (!BOTTLENECK_CANDIDATE_STAGE_IDS.has(stage.id)) continue;
    if (hasSplitAgent && stage.id === "agent_processing") continue;
    if (
      stage.measurementStatus !== MEASUREMENT_STATUS.MEASURED &&
      stage.measurementStatus !== MEASUREMENT_STATUS.DERIVED
    ) {
      continue;
    }
    if (typeof stage.durationMs !== "number" || !Number.isFinite(stage.durationMs) || stage.durationMs < 0) {
      continue;
    }
    if (!best || stage.durationMs > best.durationMs) {
      best = {
        stageId: stage.id,
        label: stage.label,
        durationMs: stage.durationMs,
        clockDomain: stage.clockDomain,
        measurementStatus: stage.measurementStatus,
      };
    }
  }
  return best;
}

function buildRestOtpWaterfall(turn, warnings) {
  const reqStart = firstEvent(turn, "otp.request_started");
  const reqEnd = firstEvent(turn, "otp.response_received");
  const playStart = firstEvent(turn, "otp.audio_play_started");
  const playEnd = firstEvent(turn, "otp.audio_ended") || firstEvent(turn, "otp.audio_stopped");
  const feAnchor = reqStart ? { ts: reqStart.monotonicMs, name: "otp.request_started" } : null;

  const stages = [
    makeIntervalStage({
      id: "otp_roundtrip",
      label: "OTP REST roundtrip",
      group: "backend",
      startEvent: reqStart,
      endEvent: reqEnd,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor: null,
      warnings,
    }),
    makeIntervalStage({
      id: "otp_audio_startup",
      label: "OTP audio decode/start",
      group: "playback",
      startEvent: reqEnd,
      endEvent: playStart,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor: null,
      note: !playStart && turn.outcome === "fallback_text_only" ? "text_only_fallback" : null,
      warnings,
    }),
    makeIntervalStage({
      id: "otp_playback",
      label: "OTP playback render",
      group: "playback",
      startEvent: playStart,
      endEvent: playEnd,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor: null,
      warnings,
    }),
  ];

  computeSameDomainOverlaps(stages);

  const clientPerceivedTtfa = computeClockSafeDuration(reqStart, playStart, CLOCK_DOMAINS.FRONTEND_MONOTONIC);
  const feEvents = (turn.events || []).filter(
    (ev) => ev?.clockDomain === CLOCK_DOMAINS.FRONTEND_MONOTONIC && typeof ev.monotonicMs === "number"
  );
  const firstEv = feEvents[0] || null;
  const lastEv = feEvents[feEvents.length - 1] || null;
  const totalMeasurable = computeClockSafeDuration(firstEv, lastEv, CLOCK_DOMAINS.FRONTEND_MONOTONIC);
  if (totalMeasurable.warning) warnings.add(totalMeasurable.warning);

  const milestones = {
    clientPerceivedTtfaMs:
      clientPerceivedTtfa.durationMs !== null
        ? {
            valueMs: clientPerceivedTtfa.durationMs,
            anchorEvent: "otp.request_started",
            clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
            measurementStatus: clientPerceivedTtfa.status,
            note: null,
          }
        : {
            valueMs: null,
            anchorEvent: "otp.request_started",
            clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
            measurementStatus: clientPerceivedTtfa.status,
            note: turn.outcome === "fallback_text_only" ? "text_only_fallback" : null,
          },
    calibratedE2eAudibleTtfaMs: {
      valueMs: null,
      clockDomain: CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED,
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
      uncertaintyMs: null,
      reason: "rest_otp_turn",
    },
    serverE2eTtfaMs: {
      valueMs: null,
      clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
    },
    firstTranscriptMs: {
      valueMs: null,
      anchor: null,
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
    },
    firstTokenMs: {
      valueMs: null,
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
    },
    firstAudioReceivedMs: {
      valueMs: null,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
    },
    frontendAudioStartupMs: {
      valueMs: stages[1].durationMs,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      measurementStatus: stages[1].measurementStatus,
    },
    bargeInStopMs: null,
    cancelPropagationMs: null,
    backendHandoffToLlmEndMs: null,
    backendHandoffToTtsEndMs: sanitizeNonNegativeMs(reqEnd?.metadata?.total_ms, warnings),
    totalMeasurableTurnMs: totalMeasurable.durationMs,
  };

  return {
    turnKey: turn.turnKey,
    turnKind: turn.turnKind,
    sessionId: turn.sessionId,
    connectionEpoch: turn.connectionEpoch,
    turnId: turn.turnId,
    responseId: turn.responseId,
    generationId: turn.generationId,
    traceId: turn.traceId,
    outcome: turn.outcome,
    startedAtWallMs: turn.startedAtWallMs,
    providers: {},
    responseMode: "deterministic",
    stages,
    milestones,
    bottleneck: selectBottleneck(stages),
    counters: { ...turn.counters },
    warnings: Array.from(warnings),
    eventCount: turn.events.length,
    droppedEventCount: turn.droppedEventCount,
  };
}

export function buildTurnWaterfall(turn, sessionCalibration = null) {
  const warnings = new Set(turn.warnings || []);
  if (turn.turnKind === "rest_otp") {
    return buildRestOtpWaterfall(turn, warnings);
  }

  const feAnchor = getFeAnchor(turn);
  const beAnchor = getBeAnchor(turn);

  const capFirst = firstEvent(turn, "capture.first_frame_sent");
  const capStartFlush = firstEvent(turn, "capture.start_flush");
  const capFlushDone = firstEvent(turn, "capture.flush_completed");
  const capInputEnd = firstEvent(turn, "capture.input_end_sent");
  const vadStart = firstEvent(turn, "vad.speech_start");
  const vadEnd = firstEvent(turn, "vad.speech_end");
  const sttPartial = firstEvent(turn, "stt.first_partial");
  const sttFinal = firstEvent(turn, "stt.final");
  const agentRes = firstEvent(turn, "turn.agent_result");
  const llmStart = firstEvent(turn, "llm.response_start");
  const llmFirstTok = firstEvent(turn, "llm.first_token");
  const llmEnd = firstEvent(turn, "llm.response_end");
  const ttsStart = firstEvent(turn, "tts.audio_start");
  const ttsFirstChunk = firstEvent(turn, "tts.first_chunk_received");
  const ttsEnd = firstEvent(turn, "tts.audio_end");
  const playFirst = firstEvent(turn, "playback.first_audio_played");
  const playEnded = firstEvent(turn, "playback.ended") || firstEvent(turn, "playback.mp3_finished");
  const playStopped = firstEvent(turn, "playback.stopped");
  const userStop = firstEvent(turn, "user.stop_requested");
  const interrupted = firstEvent(turn, "response.interrupted");
  const serverWf = firstEvent(turn, "metrics.turn_waterfall");

  // Unobservable sub-stage note when backend does not emit metrics.turn_waterfall.
  if (!serverWf) {
    warnings.add("unobservable_sub_stages");
  }

  // Direct VAD utterance span (same EndpointingStateMachine._session_created_ts clock; NOT computeClockSafeDuration).
  let vadUtteranceSpanMs = null;
  let vadSpanStatus = MEASUREMENT_STATUS.UNAVAILABLE;
  let vadSpanNote = null;
  const onsetTs = vadStart?.metadata?.vad_onset_ms;
  const endpointTs = vadEnd?.metadata?.vad_endpoint_ms;
  if (typeof onsetTs === "number" && typeof endpointTs === "number") {
    if (!Number.isFinite(onsetTs) || !Number.isFinite(endpointTs) || onsetTs < 0 || endpointTs < 0) {
      vadSpanStatus = MEASUREMENT_STATUS.INVALID;
      vadSpanNote = "invalid_timestamp";
      warnings.add("invalid_timestamp");
    } else if (endpointTs < onsetTs) {
      vadSpanStatus = MEASUREMENT_STATUS.INVALID;
      vadSpanNote = "negative_duration";
      warnings.add("negative_duration");
    } else {
      vadUtteranceSpanMs = round2(endpointTs - onsetTs);
      vadSpanStatus = MEASUREMENT_STATUS.DERIVED;
    }
  }

  const wfMeta = serverWf?.metadata || {};
  const ttsChunksSent = ttsEnd?.metadata?.chunks_sent;
  const ttsFallbackNote =
    turn.outcome === "fallback_text_only"
      ? "text_only_fallback"
      : ttsEnd?.metadata?.tts_fallback === true && ttsChunksSent === 0
        ? "fallback_after_start"
        : null;

  const isTextOnly = turn.outcome === "fallback_text_only";
  const playEndEvent = playStopped || playEnded;

  const stages = [
    makeIntervalStage({
      id: "capture_utterance",
      label: "User speech capture",
      group: "input",
      startEvent: capFirst,
      endEvent: capInputEnd || vadEnd,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor,
      statusOverride: !capInputEnd && vadEnd ? MEASUREMENT_STATUS.DERIVED : null,
      concurrentWithHint: ["stt_first_partial"],
      warnings,
    }),
    makeIntervalStage({
      id: "capture_flush_wait",
      label: "Capture flush wait",
      group: "input",
      startEvent: capStartFlush,
      endEvent: capFlushDone,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor,
      warnings,
    }),
    makeScalarStage({
      id: "vad_utterance_span",
      label: "VAD utterance span",
      group: "input",
      value: vadUtteranceSpanMs,
      status: vadSpanStatus,
      sourceEvent: vadStart && vadEnd ? "vad.speech_end" : null,
      note: vadSpanNote,
      concurrentWithHint: ["capture_utterance"],
      warnings,
    }),
    makeScalarStage({
      id: "vad_speech_duration",
      label: "VAD speech duration",
      group: "input",
      value: vadEnd?.metadata?.speech_duration_ms,
      sourceEvent: vadEnd ? "vad.speech_end" : null,
      warnings,
    }),
    makeScalarStage({
      id: "vad_silence_hangover",
      label: "VAD silence hangover",
      group: "input",
      value: vadEnd?.metadata?.silence_duration_ms,
      sourceEvent: vadEnd ? "vad.speech_end" : null,
      warnings,
    }),
    makeScalarStage({
      id: "stt_first_partial",
      label: "STT first partial (from STT WS connect)",
      group: "backend",
      value: sttPartial?.metadata?.latency_ms ?? wfMeta.stt_first_partial_ms,
      sourceEvent: sttPartial ? "stt.first_partial" : serverWf ? "metrics.turn_waterfall" : null,
      concurrentWithHint: ["capture_utterance", "stt_final"],
      warnings,
    }),
    makeScalarStage({
      id: "stt_final",
      label: "STT finalization",
      group: "backend",
      value: sttFinal?.metadata?.stt_ms ?? wfMeta.stt_final_ms,
      sourceEvent: sttFinal ? "stt.final" : serverWf ? "metrics.turn_waterfall" : null,
      warnings,
    }),
    makeScalarStage({
      id: "llm_route",
      label: "Intent routing",
      group: "backend",
      value: wfMeta.llm_route_ms,
      sourceEvent: serverWf ? "metrics.turn_waterfall" : null,
      warnings,
    }),
    makeScalarStage({
      id: "db_agent",
      label: "DB / sub-agent",
      group: "backend",
      value: wfMeta.db_agent_ms,
      sourceEvent: serverWf ? "metrics.turn_waterfall" : null,
      warnings,
    }),
    makeIntervalStage({
      id: "agent_processing",
      label: "Agent processing (combined)",
      group: "backend",
      startEvent: sttFinal,
      endEvent: agentRes,
      domain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      feAnchor,
      beAnchor,
      statusOverride: MEASUREMENT_STATUS.DERIVED,
      warnings,
    }),
    makeScalarStage({
      id: "llm_ttft",
      label: "LLM TTFT",
      group: "response",
      value: llmEnd?.metadata?.ttft_ms ?? wfMeta.llm_ttft_ms,
      sourceEvent: llmEnd ? "llm.response_end" : serverWf ? "metrics.turn_waterfall" : null,
      concurrentWithHint: ["tts_synthesis"],
      warnings,
    }),
    makeIntervalStage({
      id: "llm_generation",
      label: "LLM generation stream",
      group: "response",
      startEvent: llmStart,
      endEvent: llmEnd,
      domain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      feAnchor,
      beAnchor,
      concurrentWithHint: ["tts_synthesis", "playback_render"],
      warnings,
    }),
    makeScalarStage({
      id: "sentence_buffer",
      label: "Sentence clause buffer",
      group: "response",
      value: wfMeta.sentence_buffer_ms,
      sourceEvent: serverWf ? "metrics.turn_waterfall" : null,
      concurrentWithHint: ["llm_generation"],
      warnings,
    }),
    makeScalarStage({
      id: "tts_ttfb",
      label: "TTS TTFB (incl. pace wait)",
      group: "response",
      value: ttsEnd?.metadata?.ttfb_ms ?? wfMeta.tts_ttfb_ms,
      sourceEvent: ttsEnd ? "tts.audio_end" : serverWf ? "metrics.turn_waterfall" : null,
      concurrentWithHint: ["llm_generation"],
      warnings,
    }),
    makeIntervalStage({
      id: "tts_synthesis",
      label: "TTS synthesis stream",
      group: "response",
      startEvent: ttsStart,
      endEvent: ttsEnd,
      domain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      feAnchor,
      beAnchor,
      note: ttsChunksSent === 0 && ttsEnd?.metadata?.tts_fallback === true ? "fallback_after_start" : null,
      concurrentWithHint: ["llm_generation", "playback_render"],
      warnings,
    }),
    makeIntervalStage({
      id: "frontend_audio_startup",
      label: "Browser buffer/decode/startup",
      group: "playback",
      startEvent: ttsFirstChunk,
      endEvent: playFirst,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor,
      note: isTextOnly ? "text_only_fallback" : null,
      concurrentWithHint: ["tts_synthesis"],
      warnings,
    }),
    makeIntervalStage({
      id: "playback_render",
      label: "Playback render",
      group: "playback",
      startEvent: playFirst,
      endEvent: playEndEvent,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor,
      note: isTextOnly ? "text_only_fallback" : null,
      concurrentWithHint: ["tts_synthesis", "llm_generation"],
      warnings,
    }),
    makeScalarStage({
      id: "barge_in_cancel_server",
      label: "Server cancel propagation",
      group: "interrupt",
      value: interrupted?.metadata?.cancel_propagation_ms,
      sourceEvent: interrupted ? "response.interrupted" : null,
      concurrentWithHint: ["playback_render"],
      warnings,
    }),
    makeIntervalStage({
      id: "client_stop_to_flush",
      label: "Client stop to flush",
      group: "interrupt",
      startEvent: userStop,
      endEvent: playStopped,
      domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      feAnchor,
      beAnchor,
      note: playStopped?.metadata?.note || null,
      warnings,
    }),
    userStop &&
      playStopped &&
      interrupted &&
      (playStopped.metadata?.reason === "user_stop" ||
        interrupted.metadata?.trigger_source === "client_cancel" ||
        (typeof playStopped.monotonicMs === "number" &&
          typeof interrupted.monotonicMs === "number" &&
          playStopped.monotonicMs < interrupted.monotonicMs))
      ? {
          id: "interrupt_recv_to_flush",
          label: "Interrupt recv to flush",
          group: "interrupt",
          clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
          measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
          startEvent: interrupted.eventName || "response.interrupted",
          endEvent: playStopped.eventName || "playback.stopped",
          startOffsetMs: null,
          endOffsetMs: null,
          durationMs: null,
          overlapsWith: [],
          concurrentWithHint: [],
          note: "pre_flushed_by_client_stop",
        }
      : makeIntervalStage({
          id: "interrupt_recv_to_flush",
          label: "Interrupt recv to flush",
          group: "interrupt",
          startEvent: interrupted,
          endEvent: playStopped,
          domain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
          feAnchor,
          beAnchor,
          note: playStopped?.metadata?.note || null,
          warnings,
        }),
  ];

  computeSameDomainOverlaps(stages);

  // Headline milestones
  const clientTtfaCalc = computeClockSafeDuration(feAnchor?.event || null, playFirst, CLOCK_DOMAINS.FRONTEND_MONOTONIC);
  if (clientTtfaCalc.warning) warnings.add(clientTtfaCalc.warning);

  const firstAudioRecvCalc = computeClockSafeDuration(
    feAnchor?.event || null,
    ttsFirstChunk,
    CLOCK_DOMAINS.FRONTEND_MONOTONIC
  );
  if (firstAudioRecvCalc.warning) warnings.add(firstAudioRecvCalc.warning);

  // Calibrated cross-domain audible TTFA: playback.first_audio_played - estimatedFeMs(vad.speech_end.ts_ms)
  let calibratedTtfa = {
    valueMs: null,
    clockDomain: CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED,
    measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
    uncertaintyMs: null,
    reason: null,
  };
  if (playFirst && vadEnd && typeof vadEnd.backendMonotonicMs === "number") {
    const mapped = estimateBackendToFrontendMs(
      vadEnd.backendMonotonicMs,
      vadEnd.connectionEpoch,
      sessionCalibration
    );
    if (mapped.feMs !== null && typeof playFirst.monotonicMs === "number") {
      const delta = playFirst.monotonicMs - mapped.feMs;
      if (delta < 0) {
        calibratedTtfa = {
          valueMs: null,
          clockDomain: CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED,
          measurementStatus: MEASUREMENT_STATUS.INVALID,
          uncertaintyMs: mapped.uncertaintyMs,
          reason: "negative_duration",
        };
        warnings.add("negative_duration");
      } else {
        calibratedTtfa = {
          valueMs: round2(delta),
          clockDomain: CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED,
          measurementStatus: MEASUREMENT_STATUS.ESTIMATED,
          uncertaintyMs: mapped.uncertaintyMs,
          reason: null,
        };
      }
    } else {
      calibratedTtfa.reason = mapped.reason;
      if (mapped.reason === "no_heartbeat_sync_in_epoch") {
        warnings.add("missing_heartbeat_sync");
      }
    }
  } else if (isTextOnly) {
    calibratedTtfa.reason = "text_only_fallback";
  }

  // Server E2E TTFA (exact same backend epoch)
  let serverE2eTtfa = {
    valueMs: null,
    clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
    measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
  };
  if (typeof wfMeta.e2e_server_ttfa_ms === "number" && Number.isFinite(wfMeta.e2e_server_ttfa_ms)) {
    if (wfMeta.e2e_server_ttfa_ms < 0) {
      warnings.add("negative_duration");
      serverE2eTtfa = {
        valueMs: null,
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.INVALID,
      };
    } else {
      serverE2eTtfa = {
        valueMs: round2(wfMeta.e2e_server_ttfa_ms),
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.MEASURED,
      };
    }
  } else if (vadEnd && ttsStart) {
    const beTtfa = computeClockSafeDuration(vadEnd, ttsStart, CLOCK_DOMAINS.BACKEND_MONOTONIC);
    if (beTtfa.warning) warnings.add(beTtfa.warning);
    serverE2eTtfa = {
      valueMs: beTtfa.durationMs,
      clockDomain: CLOCK_DOMAINS.BACKEND_MONOTONIC,
      measurementStatus: beTtfa.durationMs !== null ? MEASUREMENT_STATUS.DERIVED : beTtfa.status,
    };
  }

  // Barge-in stop metric (manual client stop vs calibrated server barge-in)
  let bargeInStopMs = null;
  const clientStopStage = stages.find((s) => s.id === "client_stop_to_flush");
  if (clientStopStage && clientStopStage.durationMs !== null) {
    bargeInStopMs = {
      valueMs: clientStopStage.durationMs,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      measurementStatus: clientStopStage.measurementStatus,
      uncertaintyMs: null,
      source: "user_stop",
    };
  } else if (
    interrupted &&
    interrupted.metadata?.trigger_source === "vad_barge_in" &&
    playStopped &&
    typeof turn.bargeInVadStartBackendMs === "number"
  ) {
    const mapped = estimateBackendToFrontendMs(
      turn.bargeInVadStartBackendMs,
      turn.connectionEpoch,
      sessionCalibration
    );
    if (mapped.feMs !== null && typeof playStopped.monotonicMs === "number") {
      const delta = playStopped.monotonicMs - mapped.feMs;
      if (delta < 0) warnings.add("negative_duration");
      bargeInStopMs =
        delta >= 0
          ? {
              valueMs: round2(delta),
              clockDomain: CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED,
              measurementStatus: MEASUREMENT_STATUS.ESTIMATED,
              uncertaintyMs: mapped.uncertaintyMs,
              source: "vad_barge_in",
            }
          : {
              valueMs: null,
              clockDomain: CLOCK_DOMAINS.CROSS_DOMAIN_ESTIMATED,
              measurementStatus: MEASUREMENT_STATUS.INVALID,
              uncertaintyMs: mapped.uncertaintyMs,
              source: "vad_barge_in",
            };
    } else if (mapped.reason === "no_heartbeat_sync_in_epoch") {
      warnings.add("missing_heartbeat_sync");
    }
  } else if (typeof wfMeta.barge_in_ms === "number" && Number.isFinite(wfMeta.barge_in_ms)) {
    if (wfMeta.barge_in_ms < 0) {
      warnings.add("negative_duration");
      bargeInStopMs = {
        valueMs: null,
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.INVALID,
        uncertaintyMs: null,
        source: "server_waterfall",
      };
    } else {
      bargeInStopMs = {
        valueMs: round2(wfMeta.barge_in_ms),
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.MEASURED,
        uncertaintyMs: null,
        source: "server_waterfall",
      };
    }
  }

  // First transcript milestone with explicit anchor label
  let firstTranscriptMs = {
    valueMs: null,
    anchor: null,
    clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
    measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
  };
  if (typeof sttPartial?.metadata?.latency_ms === "number" && Number.isFinite(sttPartial.metadata.latency_ms)) {
    if (sttPartial.metadata.latency_ms < 0) {
      warnings.add("negative_duration");
      firstTranscriptMs = {
        valueMs: null,
        anchor: "stt_ws_connect",
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.INVALID,
      };
    } else {
      firstTranscriptMs = {
        valueMs: round2(sttPartial.metadata.latency_ms),
        anchor: "stt_ws_connect",
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.MEASURED,
      };
    }
  } else if (typeof sttFinal?.metadata?.stt_ms === "number" && Number.isFinite(sttFinal.metadata.stt_ms)) {
    if (sttFinal.metadata.stt_ms < 0) {
      warnings.add("negative_duration");
      firstTranscriptMs = {
        valueMs: null,
        anchor: "stt_finalize",
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.INVALID,
      };
    } else {
      firstTranscriptMs = {
        valueMs: round2(sttFinal.metadata.stt_ms),
        anchor: "stt_finalize",
        clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
        measurementStatus: MEASUREMENT_STATUS.MEASURED,
      };
    }
  }

  const feEvents = (turn.events || []).filter(
    (ev) => ev?.clockDomain === CLOCK_DOMAINS.FRONTEND_MONOTONIC
  );
  const firstEv = feEvents[0] || null;
  const lastEv = feEvents[feEvents.length - 1] || null;
  const totalMeasurable = computeClockSafeDuration(firstEv, lastEv, CLOCK_DOMAINS.FRONTEND_MONOTONIC);
  if (totalMeasurable.warning) warnings.add(totalMeasurable.warning);

  const frontendAudioStartupStage = stages.find((s) => s.id === "frontend_audio_startup");

  const rawTtft =
    typeof llmEnd?.metadata?.ttft_ms === "number" && Number.isFinite(llmEnd.metadata.ttft_ms)
      ? llmEnd.metadata.ttft_ms
      : typeof wfMeta.llm_ttft_ms === "number" && Number.isFinite(wfMeta.llm_ttft_ms)
        ? wfMeta.llm_ttft_ms
        : null;
  let firstTokenMs;
  if (rawTtft === null) {
    firstTokenMs = {
      valueMs: null,
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.UNAVAILABLE,
      note: llmFirstTok ? null : llmStart?.metadata?.mode === "deterministic" ? "deterministic_mode" : null,
    };
  } else if (rawTtft < 0) {
    warnings.add("negative_duration");
    firstTokenMs = {
      valueMs: null,
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.INVALID,
      note: "negative_duration",
    };
  } else {
    firstTokenMs = {
      valueMs: round2(rawTtft),
      clockDomain: CLOCK_DOMAINS.BACKEND_REPORTED,
      measurementStatus: MEASUREMENT_STATUS.MEASURED,
      note: llmFirstTok ? null : llmStart?.metadata?.mode === "deterministic" ? "deterministic_mode" : null,
    };
  }

  const milestones = {
    clientPerceivedTtfaMs: {
      valueMs: clientTtfaCalc.durationMs,
      anchorEvent: feAnchor?.name || null,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      measurementStatus: clientTtfaCalc.status,
      note: isTextOnly
        ? "text_only_fallback"
        : feAnchor?.isDownlinkExcluded
          ? "excludes_downlink_before_vad_end_recv"
          : null,
    },
    calibratedE2eAudibleTtfaMs: calibratedTtfa,
    serverE2eTtfaMs: serverE2eTtfa,
    firstTranscriptMs,
    firstTokenMs,
    firstAudioReceivedMs: {
      valueMs: firstAudioRecvCalc.durationMs,
      anchorEvent: feAnchor?.name || null,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      measurementStatus: firstAudioRecvCalc.status,
      note: ttsFallbackNote,
    },
    frontendAudioStartupMs: {
      valueMs: frontendAudioStartupStage?.durationMs ?? null,
      clockDomain: CLOCK_DOMAINS.FRONTEND_MONOTONIC,
      measurementStatus: frontendAudioStartupStage?.measurementStatus ?? MEASUREMENT_STATUS.UNAVAILABLE,
      note: ttsFallbackNote,
    },
    bargeInStopMs,
    cancelPropagationMs: sanitizeNonNegativeMs(interrupted?.metadata?.cancel_propagation_ms, warnings),
    backendHandoffToLlmEndMs: sanitizeNonNegativeMs(llmEnd?.metadata?.total_ms, warnings),
    backendHandoffToTtsEndMs: sanitizeNonNegativeMs(ttsEnd?.metadata?.total_ms, warnings),
    totalMeasurableTurnMs: totalMeasurable.durationMs,
  };

  if (feAnchor && !vadEnd && !capInputEnd) {
    warnings.add("missing_vad_endpoint");
  }

  return {
    turnKey: turn.turnKey,
    turnKind: turn.turnKind,
    sessionId: turn.sessionId,
    connectionEpoch: turn.connectionEpoch,
    turnId: turn.turnId,
    responseId: turn.responseId,
    generationId: turn.generationId,
    traceId: turn.traceId,
    outcome: turn.outcome,
    startedAtWallMs: turn.startedAtWallMs,
    providers: {
      stt: sttFinal?.metadata?.provider || sttPartial?.metadata?.provider || wfMeta.stt_provider || null,
      llm: llmStart?.metadata?.provider || llmEnd?.metadata?.provider || wfMeta.llm_provider || null,
      tts: ttsStart?.metadata?.provider || ttsEnd?.metadata?.provider || wfMeta.tts_provider || null,
    },
    responseMode: agentRes?.metadata?.response_mode_effective || llmStart?.metadata?.mode || wfMeta.mode || null,
    stages,
    milestones,
    bottleneck: selectBottleneck(stages),
    counters: { ...turn.counters },
    warnings: Array.from(warnings),
    eventCount: turn.events.length,
    droppedEventCount: turn.droppedEventCount,
  };
}

export function buildSessionSummary(sessionEvents, calibration, activeEpoch = null) {
  const byName = new Map();
  let targetEpoch =
    typeof activeEpoch === "number" && Number.isInteger(activeEpoch) && activeEpoch >= 0
      ? activeEpoch
      : null;
  if (targetEpoch === null) {
    for (const ev of sessionEvents || []) {
      if (
        (ev.eventName === "ws.connect_started" ||
          ev.eventName === "ws.open" ||
          ev.eventName === "ws.session_ready") &&
        typeof ev.connectionEpoch === "number" &&
        ev.connectionEpoch > 0
      ) {
        targetEpoch = targetEpoch === null ? ev.connectionEpoch : Math.max(targetEpoch, ev.connectionEpoch);
      }
    }
  }
  const wsByName = new Map();
  for (const ev of sessionEvents || []) {
    if (!byName.has(ev.eventName)) byName.set(ev.eventName, ev);
    if (
      targetEpoch !== null &&
      ev.connectionEpoch === targetEpoch &&
      !wsByName.has(ev.eventName)
    ) {
      wsByName.set(ev.eventName, ev);
    }
  }
  const sessStart = byName.get("session.start_requested") || null;
  const sessCreated = byName.get("session.created") || null;
  const wsStart = wsByName.get("ws.connect_started") || null;
  const wsOpen = wsByName.get("ws.open") || null;
  const wsReady = wsByName.get("ws.session_ready") || null;
  const calMatchesEpoch =
    Boolean(calibration) && (targetEpoch === null || calibration.epoch === targetEpoch);
  const validRttMs =
    calMatchesEpoch &&
    typeof calibration.rttMs === "number" &&
    Number.isFinite(calibration.rttMs) &&
    calibration.rttMs >= 0;
  const validOffsetMs =
    calMatchesEpoch &&
    typeof calibration.serverOffsetMs === "number" &&
    Number.isFinite(calibration.serverOffsetMs);
  const validAnchors =
    calMatchesEpoch &&
    typeof calibration.anchorFeMs === "number" &&
    Number.isFinite(calibration.anchorFeMs) &&
    typeof calibration.anchorServerTsMs === "number" &&
    Number.isFinite(calibration.anchorServerTsMs);

  return {
    sessionCreateMs: computeClockSafeDuration(sessStart, sessCreated, CLOCK_DOMAINS.FRONTEND_MONOTONIC).durationMs,
    wsHandshakeMs: computeClockSafeDuration(wsStart, wsOpen, CLOCK_DOMAINS.FRONTEND_MONOTONIC).durationMs,
    wsReadinessMs: computeClockSafeDuration(wsOpen, wsReady, CLOCK_DOMAINS.FRONTEND_MONOTONIC).durationMs,
    rttMs: validRttMs ? round2(calibration.rttMs) : null,
    serverOffsetMs: validOffsetMs ? round2(calibration.serverOffsetMs) : null,
    heartbeatEpoch: calMatchesEpoch ? calibration.epoch ?? null : null,
    hasHeartbeatSync: validAnchors && validRttMs,
  };
}

function fmtMs(val, suffix = "ms") {
  return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(1)} ${suffix}` : "n/a";
}

/**
 * Deterministic human-readable waterfall summary for logs, copy/export, or UI <pre>.
 */
export function formatWaterfallText(waterfall) {
  if (!waterfall) return "No latency waterfall recorded yet.";
  const lines = [];
  lines.push(
    `Turn ${waterfall.turnKey} [${waterfall.turnKind}] outcome=${waterfall.outcome} epoch=${waterfall.connectionEpoch} gen=${waterfall.generationId}`
  );
  lines.push(
    `  trace=${waterfall.traceId} server_turn=${waterfall.turnId || "none"} resp=${waterfall.responseId || "none"} mode=${waterfall.responseMode || "unknown"}`
  );
  const m = waterfall.milestones || {};
  lines.push(
    `  TTFA(client)=${fmtMs(m.clientPerceivedTtfaMs?.valueMs)} [${m.clientPerceivedTtfaMs?.measurementStatus || "unavailable"}${m.clientPerceivedTtfaMs?.anchorEvent ? `, anchor=${m.clientPerceivedTtfaMs.anchorEvent}` : ""}]`
  );
  if (m.calibratedE2eAudibleTtfaMs) {
    const c = m.calibratedE2eAudibleTtfaMs;
    const unc = typeof c.uncertaintyMs === "number" ? ` ±${c.uncertaintyMs.toFixed(1)}ms` : "";
    lines.push(
      `  TTFA(calibrated)=${fmtMs(c.valueMs)}${unc} [${c.measurementStatus}${c.reason ? `, ${c.reason}` : ""}]`
    );
  }
  lines.push(
    `  TTFA(server)=${fmtMs(m.serverE2eTtfaMs?.valueMs)} [${m.serverE2eTtfaMs?.measurementStatus || "unavailable"}] | FirstTok=${fmtMs(m.firstTokenMs?.valueMs)} | AudioStartup=${fmtMs(m.frontendAudioStartupMs?.valueMs)}`
  );
  if (m.bargeInStopMs) {
    lines.push(
      `  BargeInStop=${fmtMs(m.bargeInStopMs.valueMs)} [${m.bargeInStopMs.measurementStatus}, ${m.bargeInStopMs.source}] | ServerCancel=${fmtMs(m.cancelPropagationMs)}`
    );
  }
  if (waterfall.bottleneck) {
    lines.push(
      `  Bottleneck=${waterfall.bottleneck.stageId} (${fmtMs(waterfall.bottleneck.durationMs)}, ${waterfall.bottleneck.clockDomain}, ${waterfall.bottleneck.measurementStatus})`
    );
  }
  lines.push("  Stages:");
  for (const s of waterfall.stages || []) {
    const offsetStr =
      typeof s.startOffsetMs === "number" && typeof s.endOffsetMs === "number"
        ? ` [${s.startOffsetMs.toFixed(1)}..${s.endOffsetMs.toFixed(1)}]`
        : "";
    const overlapStr = s.overlapsWith?.length ? ` overlaps={${s.overlapsWith.join(",")}}` : "";
    const noteStr = s.note ? ` note=${s.note}` : "";
    lines.push(
      `    - ${s.id}: ${fmtMs(s.durationMs)} (${s.clockDomain}, ${s.measurementStatus})${offsetStr}${overlapStr}${noteStr}`
    );
  }
  if (waterfall.warnings?.length) {
    lines.push(`  Warnings: ${waterfall.warnings.join(", ")}`);
  }
  return lines.join("\n");
}
