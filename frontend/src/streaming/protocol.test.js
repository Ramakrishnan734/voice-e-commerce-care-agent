import { describe, expect, it } from "vitest";
import { isStreamingVoiceEnabled } from "./featureFlag.js";
import {
  CODEC_MP3,
  CODEC_PCM_S16LE_16K,
  CODEC_PCM_S16LE_24K,
  CODEC_PCM_S16LE_8K,
  FLAG_EOS,
  FLAG_FIRST_AUDIO_CHUNK,
  FRAME_DOWNLINK,
  FRAME_UPLINK,
  MAX_BINARY_PAYLOAD_BYTES,
  MAX_JSON_MESSAGE_BYTES,
  PROTOCOL_VERSION,
  ProtocolValidationError,
  SequenceTracker,
  buildJsonEnvelope,
  codecToSampleRate,
  packBinaryFrame,
  resolveWebSocketUrl,
  unpackBinaryFrame,
  validateJsonEnvelope,
} from "./protocol.js";

function hexToBytes(hex) {
  const clean = hex.replace(/\s+/g, "");
  const out = new Uint8Array(clean.length / 2);
  for (let i = 0; i < out.length; i += 1) {
    out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

function bytesToHex(bytes) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

describe("isStreamingVoiceEnabled (Decision D1)", () => {
  it("defaults safely to false for undefined, empty, false, and non-true strings", () => {
    expect(isStreamingVoiceEnabled(undefined)).toBe(false);
    expect(isStreamingVoiceEnabled(null)).toBe(false);
    expect(isStreamingVoiceEnabled("")).toBe(false);
    expect(isStreamingVoiceEnabled("false")).toBe(false);
    expect(isStreamingVoiceEnabled("0")).toBe(false);
    expect(isStreamingVoiceEnabled("1")).toBe(false);
    expect(isStreamingVoiceEnabled("yes")).toBe(false);
    expect(isStreamingVoiceEnabled("true")).toBe(true);
    expect(isStreamingVoiceEnabled(" TRUE ")).toBe(true);
    expect(isStreamingVoiceEnabled(true)).toBe(true);
  });
});

describe("VoiceCare v2.0 binary framing (canonical vectors)", () => {
  it("decodes and round-trips canonical valid vectors V1, V2, V3", () => {
    const v1Hex = "020101000000000000000001000000200000e80318fcff7f";
    const v1 = unpackBinaryFrame(hexToBytes(v1Hex));
    expect(v1).toMatchObject({
      version: PROTOCOL_VERSION,
      frameType: FRAME_UPLINK,
      codec: CODEC_PCM_S16LE_16K,
      flags: 0,
      generationId: 0,
      seq: 1,
      tsMs: 32,
    });
    expect(v1.payload.byteLength).toBe(8);
    expect(bytesToHex(packBinaryFrame(v1))).toBe(v1Hex);

    const v2Hex = "0202020400000003000000070000019c000200fe";
    const v2 = unpackBinaryFrame(hexToBytes(v2Hex));
    expect(v2).toMatchObject({
      version: PROTOCOL_VERSION,
      frameType: FRAME_DOWNLINK,
      codec: CODEC_PCM_S16LE_24K,
      flags: FLAG_FIRST_AUDIO_CHUNK,
      generationId: 3,
      seq: 7,
      tsMs: 412,
    });
    expect(v2.payload.byteLength).toBe(4);
    expect(bytesToHex(packBinaryFrame(v2))).toBe(v2Hex);

    const v3Hex = "02010101000000000000002a00000540";
    const v3 = unpackBinaryFrame(hexToBytes(v3Hex));
    expect(v3).toMatchObject({
      version: PROTOCOL_VERSION,
      frameType: FRAME_UPLINK,
      codec: CODEC_PCM_S16LE_16K,
      flags: FLAG_EOS,
      generationId: 0,
      seq: 42,
      tsMs: 1344,
    });
    expect(v3.payload.byteLength).toBe(0);
    expect(bytesToHex(packBinaryFrame(v3))).toBe(v3Hex);
  });

  it("rejects all 12 canonical negative validation vectors N1-N12 with exact error codes", () => {
    const cases = [
      ["N1", "0201010000000000", "truncated_frame"],
      ["N2", "01010101000000000000000100000000", "unsupported_version"],
      ["N3", "02090101000000000000000100000000", "invalid_frame_type"],
      ["N4", "02010f01000000000000000100000000", "invalid_codec"],
      ["N5", "02010110000000000000000100000000", "reserved_flags_set"],
      ["N6", "02010108000000000000000100000000", "unsupported_extension"],
      ["N7", "02010101000000010000000100000000", "invalid_uplink_generation"],
      ["N8", "02020101000000000000000100000000", "invalid_downlink_generation"],
      ["N9", "02010101000000000000000000000000", "invalid_sequence"],
      ["N10", "02010100000000000000000100000000", "empty_audio_payload"],
      ["N11", "02010100000000000000000100000000010203", "misaligned_pcm_payload"],
      ["N12", "02010300000000000000000100000000fffb", "unsupported_uplink_codec"],
    ];

    for (const [id, hex, expectedCode] of cases) {
      let caught = null;
      try {
        unpackBinaryFrame(hexToBytes(hex));
      } catch (err) {
        caught = err;
      }
      expect(caught, `${id} should throw`).toBeInstanceOf(ProtocolValidationError);
      expect(caught.code, `${id} error code`).toBe(expectedCode);
    }
  });

  it("enforces payload_too_large and permits odd MP3 downlink payloads", () => {
    const oversized = new Uint8Array(16 + MAX_BINARY_PAYLOAD_BYTES + 1);
    oversized[0] = PROTOCOL_VERSION;
    oversized[1] = FRAME_DOWNLINK;
    oversized[2] = CODEC_PCM_S16LE_24K;
    oversized[7] = 1;
    oversized[11] = 1;
    expect(() => unpackBinaryFrame(oversized)).toThrow(ProtocolValidationError);
    try {
      unpackBinaryFrame(oversized);
    } catch (err) {
      expect(err.code).toBe("payload_too_large");
    }

    const mp3Odd = packBinaryFrame({
      frameType: FRAME_DOWNLINK,
      codec: CODEC_MP3,
      generationId: 2,
      seq: 1,
      tsMs: 50,
      payload: new Uint8Array([0xff, 0xfb, 0x90]),
    });
    expect(unpackBinaryFrame(mp3Odd).payload.byteLength).toBe(3);
  });

  it("rejects non-bytes input and maps PCM codec sample rates", () => {
    expect(() => unpackBinaryFrame("not-bytes")).toThrow(ProtocolValidationError);
    expect(codecToSampleRate(CODEC_PCM_S16LE_8K)).toBe(8000);
    expect(codecToSampleRate(CODEC_PCM_S16LE_16K)).toBe(16000);
    expect(codecToSampleRate(CODEC_PCM_S16LE_24K)).toBe(24000);
    expect(codecToSampleRate(CODEC_MP3)).toBeNull();
  });
});

describe("SequenceTracker", () => {
  it("accepts in-order, records gaps without stalling, drops duplicates/late frames, and resets", () => {
    const tracker = new SequenceTracker();
    expect(tracker.observe(1)).toBe(true);
    expect(tracker.observe(4)).toBe(true);
    expect(tracker.droppedCount).toBe(2);
    expect(tracker.lastGapSize).toBe(2);
    expect(tracker.observe(4)).toBe(false);
    expect(tracker.observe(2)).toBe(false);
    expect(tracker.outOfOrderCount).toBe(2);
    expect(tracker.observe(5)).toBe(true);
    tracker.reset();
    expect(tracker.expectedSeq).toBe(1);
    expect(tracker.droppedCount).toBe(0);
    expect(tracker.outOfOrderCount).toBe(0);
    expect(() => tracker.observe(0)).toThrow(ProtocolValidationError);
  });
});

describe("JSON control envelope validation & WS URL resolution", () => {
  it("builds and validates envelopes and rejects malformed/oversized/wrong-version JSON", () => {
    const raw = buildJsonEnvelope({
      eventType: "session.start",
      sessionId: "sess-1",
      seq: 1,
      tsMs: 12,
      payload: { response_mode: "llm_stream" },
    });
    const parsed = validateJsonEnvelope(raw);
    expect(parsed.v).toBe(2);
    expect(parsed.type).toBe("session.start");
    expect(parsed.turn_id).toBeNull();

    expect(() => validateJsonEnvelope("{bad")).toThrow(ProtocolValidationError);
    expect(() => validateJsonEnvelope("[]")).toThrow(ProtocolValidationError);
    expect(() =>
      validateJsonEnvelope(JSON.stringify({ v: 1, type: "ping", session_id: "s", generation_id: 0, seq: 1, ts_ms: 0, payload: {} }))
    ).toThrow(/Envelope v must be 2/);
    expect(() =>
      validateJsonEnvelope(
        JSON.stringify({
          v: 2,
          type: "ping",
          session_id: "s",
          generation_id: 0,
          seq: 1,
          ts_ms: 0,
          payload: { pad: "x".repeat(MAX_JSON_MESSAGE_BYTES) },
        })
      )
    ).toThrow(ProtocolValidationError);
  });

  it("derives ws:// and wss:// URLs cleanly with encoded session_id and rejects empty/dot IDs", () => {
    expect(resolveWebSocketUrl("sess 1/a", { apiBase: "http://127.0.0.1:8000" })).toBe(
      "ws://127.0.0.1:8000/api/v1/sessions/sess%201%2Fa/stream"
    );
    expect(resolveWebSocketUrl("s2", { apiBase: "https://care.example.com/" })).toBe(
      "wss://care.example.com/api/v1/sessions/s2/stream"
    );
    expect(resolveWebSocketUrl("s3", { apiBase: "", origin: "https://care.example.com" })).toBe(
      "wss://care.example.com/api/v1/sessions/s3/stream"
    );
    for (const badId of ["", "   ", ".", ".."]) {
      expect(() => resolveWebSocketUrl(badId, { apiBase: "http://127.0.0.1:8000" })).toThrow(
        ProtocolValidationError
      );
    }
  });

  it("validates JSON envelope field error codes strictly", () => {
    const base = { v: 2, type: "ping", session_id: "s1", generation_id: 0, seq: 1, ts_ms: 0, payload: {} };
    const cases = [
      [{ ...base, type: "" }, "invalid_type"],
      [{ ...base, session_id: "" }, "invalid_session_id"],
      [{ ...base, turn_id: 123 }, "invalid_turn_id"],
      [{ ...base, response_id: false }, "invalid_response_id"],
      [{ ...base, generation_id: -1 }, "invalid_generation_id"],
      [{ ...base, seq: 0 }, "invalid_sequence"],
      [{ ...base, ts_ms: -5 }, "invalid_timestamp"],
      [{ ...base, payload: [] }, "invalid_payload"],
    ];
    for (const [obj, code] of cases) {
      let caught = null;
      try {
        validateJsonEnvelope(JSON.stringify(obj));
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ProtocolValidationError);
      expect(caught.code).toBe(code);
    }
    const { payload: _omit, ...missingPayload } = base;
    expect(() => validateJsonEnvelope(JSON.stringify(missingPayload))).toThrow(/Missing required field/);
  });
});
