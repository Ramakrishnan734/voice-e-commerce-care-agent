/**
 * VoiceCare Streaming Protocol v2.0 — browser binary framing, JSON envelopes,
 * sequence tracking, and WebSocket URL resolution.
 *
 * Normative contract: docs/STREAMING_PROTOCOL.md & backend/app/services/streaming/protocol.py.
 * Binary header layout: !BBBBIII (16 bytes, big-endian, zero padding).
 * Raw PCM16 payload samples are little-endian Int16.
 */

import { resolveApiBase } from "../api/voiceApi.js";

export const PROTOCOL_VERSION = 0x02;
export const HEADER_SIZE = 16;
export const MAX_UINT8 = 0xff;
export const MAX_UINT32 = 0xffffffff;

export const MAX_BINARY_PAYLOAD_BYTES = 65536;
export const MAX_JSON_MESSAGE_BYTES = 32768;

export const FRAME_UPLINK = 0x01;
export const FRAME_DOWNLINK = 0x02;
export const VALID_FRAME_TYPES = new Set([FRAME_UPLINK, FRAME_DOWNLINK]);

export const CODEC_PCM_S16LE_16K = 0x01;
export const CODEC_PCM_S16LE_24K = 0x02;
export const CODEC_MP3 = 0x03;
export const CODEC_PCM_S16LE_8K = 0x04;

export const PCM16_CODECS = new Set([
  CODEC_PCM_S16LE_16K,
  CODEC_PCM_S16LE_24K,
  CODEC_PCM_S16LE_8K,
]);
export const VALID_CODECS = new Set([...PCM16_CODECS, CODEC_MP3]);

export const CODEC_SAMPLE_RATES = Object.freeze({
  [CODEC_PCM_S16LE_16K]: 16000,
  [CODEC_PCM_S16LE_24K]: 24000,
  [CODEC_PCM_S16LE_8K]: 8000,
});

export const FLAG_EOS = 0x01;
export const FLAG_CLIENT_VAD_SPEECH = 0x02;
export const FLAG_FIRST_AUDIO_CHUNK = 0x04;
export const FLAG_EXT_HEADER = 0x08;
export const RESERVED_FLAGS_MASK = 0xf0;

export const WS_CLOSE_NORMAL = 1000;
export const WS_CLOSE_POLICY_VIOLATION = 1008;
export const WS_CLOSE_MESSAGE_TOO_BIG = 1009;
export const WS_CLOSE_INTERNAL_ERROR = 1011;
export const WS_CLOSE_ORIGIN_FORBIDDEN = 4003;
export const WS_CLOSE_SESSION_NOT_FOUND = 4004;
export const WS_CLOSE_CONCURRENCY_LIMIT = 4029;

export const NON_RECONNECTABLE_CLOSE_CODES = new Set([
  WS_CLOSE_NORMAL,
  WS_CLOSE_POLICY_VIOLATION,
  WS_CLOSE_MESSAGE_TOO_BIG,
  WS_CLOSE_ORIGIN_FORBIDDEN,
  WS_CLOSE_SESSION_NOT_FOUND,
  WS_CLOSE_CONCURRENCY_LIMIT,
]);

const REQUIRED_JSON_FIELDS = [
  "v",
  "type",
  "session_id",
  "generation_id",
  "seq",
  "ts_ms",
  "payload",
];

const textEncoder = new TextEncoder();

export class ProtocolValidationError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "ProtocolValidationError";
    this.code = code;
  }
}

function isStrictInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function checkUintRange(name, value, minVal, maxVal, code) {
  if (!isStrictInt(value) || value < minVal || value > maxVal) {
    throw new ProtocolValidationError(
      code,
      `Field '${name}' must be an integer in [${minVal}, ${maxVal}], got ${String(value)}.`
    );
  }
}

function toUint8Array(input) {
  if (input instanceof Uint8Array) {
    return input;
  }
  if (input instanceof ArrayBuffer) {
    return new Uint8Array(input);
  }
  if (ArrayBuffer.isView(input)) {
    return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  }
  throw new ProtocolValidationError("invalid_frame", "Binary frame must be bytes-like.");
}

export function codecToSampleRate(codec) {
  return CODEC_SAMPLE_RATES[codec] ?? null;
}

export function packBinaryFrame({
  frameType,
  codec,
  generationId,
  seq,
  tsMs,
  payload,
  flags = 0x00,
  version = PROTOCOL_VERSION,
  extHeaderNegotiated = false,
  maxPayloadBytes = MAX_BINARY_PAYLOAD_BYTES,
}) {
  checkUintRange("version", version, 0, MAX_UINT8, "unsupported_version");
  checkUintRange("frameType", frameType, 0, MAX_UINT8, "invalid_frame_type");
  checkUintRange("codec", codec, 0, MAX_UINT8, "invalid_codec");
  checkUintRange("flags", flags, 0, MAX_UINT8, "reserved_flags_set");
  checkUintRange(
    "generationId",
    generationId,
    0,
    MAX_UINT32,
    frameType === FRAME_UPLINK ? "invalid_uplink_generation" : "invalid_downlink_generation"
  );
  checkUintRange("seq", seq, 1, MAX_UINT32, "invalid_sequence");
  checkUintRange("tsMs", tsMs, 0, MAX_UINT32, "invalid_timestamp");

  let payloadBytes;
  try {
    payloadBytes = toUint8Array(payload);
  } catch {
    throw new ProtocolValidationError("invalid_payload", "Audio payload must be bytes-like.");
  }

  const out = new Uint8Array(HEADER_SIZE + payloadBytes.byteLength);
  const view = new DataView(out.buffer, out.byteOffset, out.byteLength);
  view.setUint8(0, version);
  view.setUint8(1, frameType);
  view.setUint8(2, codec);
  view.setUint8(3, flags);
  view.setUint32(4, generationId, false);
  view.setUint32(8, seq, false);
  view.setUint32(12, tsMs, false);
  out.set(payloadBytes, HEADER_SIZE);

  unpackBinaryFrame(out, { extHeaderNegotiated, maxPayloadBytes });
  return out;
}

export function unpackBinaryFrame(
  raw,
  { extHeaderNegotiated = false, maxPayloadBytes = MAX_BINARY_PAYLOAD_BYTES } = {}
) {
  const bytes = toUint8Array(raw);
  if (bytes.byteLength < HEADER_SIZE) {
    throw new ProtocolValidationError(
      "truncated_frame",
      `Frame length ${bytes.byteLength} < ${HEADER_SIZE}.`
    );
  }

  const view = new DataView(bytes.buffer, bytes.byteOffset, HEADER_SIZE);
  const version = view.getUint8(0);
  const frameType = view.getUint8(1);
  const codec = view.getUint8(2);
  const flags = view.getUint8(3);
  const generationId = view.getUint32(4, false);
  const seq = view.getUint32(8, false);
  const tsMs = view.getUint32(12, false);

  if (version !== PROTOCOL_VERSION) {
    throw new ProtocolValidationError(
      "unsupported_version",
      `Unsupported version: 0x${version.toString(16)}.`
    );
  }
  if (!VALID_FRAME_TYPES.has(frameType)) {
    throw new ProtocolValidationError(
      "invalid_frame_type",
      `Invalid frame_type: 0x${frameType.toString(16)}.`
    );
  }
  if (!VALID_CODECS.has(codec)) {
    throw new ProtocolValidationError(
      "invalid_codec",
      `Invalid codec: 0x${codec.toString(16)}.`
    );
  }
  if ((flags & RESERVED_FLAGS_MASK) !== 0) {
    throw new ProtocolValidationError(
      "reserved_flags_set",
      `Reserved flag bits set: 0x${flags.toString(16)}.`
    );
  }
  if ((flags & FLAG_EXT_HEADER) !== 0 && !extHeaderNegotiated) {
    throw new ProtocolValidationError("unsupported_extension", "FLAG_EXT_HEADER not negotiated.");
  }
  if (frameType === FRAME_UPLINK && codec === CODEC_MP3) {
    throw new ProtocolValidationError("unsupported_uplink_codec", "MP3 forbidden on uplink.");
  }
  if (frameType === FRAME_UPLINK && generationId !== 0) {
    throw new ProtocolValidationError("invalid_uplink_generation", "Uplink generation_id must be 0.");
  }
  if (frameType === FRAME_DOWNLINK && generationId === 0) {
    throw new ProtocolValidationError(
      "invalid_downlink_generation",
      "Downlink generation_id must be >= 1."
    );
  }
  if (seq === 0) {
    throw new ProtocolValidationError("invalid_sequence", "Sequence number must be >= 1.");
  }

  const payloadLength = bytes.byteLength - HEADER_SIZE;
  if (payloadLength > maxPayloadBytes) {
    throw new ProtocolValidationError(
      "payload_too_large",
      `Payload ${payloadLength} exceeds ${maxPayloadBytes} bytes.`
    );
  }
  if (payloadLength === 0 && (flags & FLAG_EOS) === 0) {
    throw new ProtocolValidationError("empty_audio_payload", "Empty payload requires FLAG_EOS.");
  }
  if (PCM16_CODECS.has(codec) && payloadLength % 2 !== 0) {
    throw new ProtocolValidationError(
      "misaligned_pcm_payload",
      `PCM16 payload byte length ${payloadLength} is odd.`
    );
  }

  const payload = bytes.subarray(HEADER_SIZE);
  return {
    version,
    frameType,
    codec,
    flags,
    generationId,
    seq,
    tsMs,
    payload,
  };
}

export class SequenceTracker {
  constructor() {
    this.reset();
  }

  reset() {
    this.expectedSeq = 1;
    this.droppedCount = 0;
    this.outOfOrderCount = 0;
    this.lastGapSize = 0;
  }

  observe(seq) {
    checkUintRange("seq", seq, 1, MAX_UINT32, "invalid_sequence");
    this.lastGapSize = 0;
    if (seq < this.expectedSeq) {
      this.outOfOrderCount += 1;
      return false;
    }
    if (seq > this.expectedSeq) {
      const gap = seq - this.expectedSeq;
      this.droppedCount += gap;
      this.lastGapSize = gap;
    }
    this.expectedSeq = seq + 1;
    return true;
  }
}

export function validateJsonEnvelope(rawText, { maxBytes = MAX_JSON_MESSAGE_BYTES } = {}) {
  if (typeof rawText !== "string") {
    throw new ProtocolValidationError("invalid_json", "JSON control message must be text.");
  }
  const encodedLength = textEncoder.encode(rawText).byteLength;
  if (encodedLength > maxBytes) {
    throw new ProtocolValidationError(
      "json_too_large",
      `JSON message ${encodedLength} exceeds ${maxBytes} bytes.`
    );
  }

  let data;
  try {
    data = JSON.parse(rawText);
  } catch (err) {
    throw new ProtocolValidationError("invalid_json", `Malformed JSON: ${err.message}`);
  }

  if (!isPlainObject(data)) {
    throw new ProtocolValidationError("invalid_envelope", "Envelope must be a JSON object.");
  }
  for (const field of REQUIRED_JSON_FIELDS) {
    if (!(field in data)) {
      throw new ProtocolValidationError("missing_field", `Missing required field '${field}'.`);
    }
  }
  if (!isStrictInt(data.v) || data.v !== PROTOCOL_VERSION) {
    throw new ProtocolValidationError(
      "unsupported_version",
      `Envelope v must be ${PROTOCOL_VERSION}.`
    );
  }
  if (typeof data.type !== "string" || !data.type) {
    throw new ProtocolValidationError("invalid_type", "Field 'type' must be a non-empty string.");
  }
  if (typeof data.session_id !== "string" || !data.session_id) {
    throw new ProtocolValidationError("invalid_session_id", "Field 'session_id' required.");
  }
  for (const optField of ["turn_id", "response_id"]) {
    if (optField in data && data[optField] !== null && typeof data[optField] !== "string") {
      throw new ProtocolValidationError(
        `invalid_${optField}`,
        `Field '${optField}' must be string or null.`
      );
    }
  }
  checkUintRange("generation_id", data.generation_id, 0, MAX_UINT32, "invalid_generation_id");
  checkUintRange("seq", data.seq, 1, MAX_UINT32, "invalid_sequence");
  if (!isStrictInt(data.ts_ms) || data.ts_ms < 0 || !Number.isSafeInteger(data.ts_ms)) {
    throw new ProtocolValidationError(
      "invalid_timestamp",
      `Field 'ts_ms' must be a non-negative safe integer, got ${String(data.ts_ms)}.`
    );
  }
  if (!isPlainObject(data.payload)) {
    throw new ProtocolValidationError("invalid_payload", "payload must be a JSON object.");
  }
  return data;
}

export function buildJsonEnvelope({
  eventType,
  sessionId,
  seq,
  tsMs,
  payload = {},
  generationId = 0,
  turnId = null,
  responseId = null,
  maxBytes = MAX_JSON_MESSAGE_BYTES,
}) {
  const envelope = {
    v: PROTOCOL_VERSION,
    type: eventType,
    session_id: sessionId,
    turn_id: turnId,
    response_id: responseId,
    generation_id: generationId,
    seq,
    ts_ms: tsMs,
    payload,
  };
  const raw = JSON.stringify(envelope);
  validateJsonEnvelope(raw, { maxBytes });
  return raw;
}

export function resolveWebSocketUrl(sessionId, { apiBase, origin } = {}) {
  const normalizedId = typeof sessionId === "string" ? sessionId.trim() : String(sessionId ?? "").trim();
  if (!normalizedId || normalizedId === "." || normalizedId === "..") {
    throw new ProtocolValidationError(
      "invalid_session_id",
      "sessionId must be a non-empty identifier."
    );
  }
  const rawBase = apiBase !== undefined ? resolveApiBase(apiBase) : resolveApiBase();
  const fallbackOrigin =
    origin ??
    (typeof globalThis.window !== "undefined" && globalThis.window?.location?.origin
      ? globalThis.window.location.origin
      : "http://127.0.0.1:8000");

  const resolved = rawBase ? new URL(rawBase, fallbackOrigin) : new URL(fallbackOrigin);
  if (resolved.protocol === "https:") {
    resolved.protocol = "wss:";
  } else if (resolved.protocol === "http:") {
    resolved.protocol = "ws:";
  } else if (resolved.protocol !== "ws:" && resolved.protocol !== "wss:") {
    throw new ProtocolValidationError(
      "invalid_ws_scheme",
      `Unsupported URL protocol '${resolved.protocol}' for WebSocket connection.`
    );
  }

  const basePath = resolved.pathname.replace(/\/+$/, "");
  resolved.pathname = `${basePath}/api/v1/sessions/${encodeURIComponent(normalizedId)}/stream`;
  resolved.search = "";
  resolved.hash = "";
  return resolved.toString();
}
