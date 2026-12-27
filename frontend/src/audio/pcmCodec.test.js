import { describe, expect, it } from "vitest";
import {
  LinearResampler,
  decodePcm16LeToFloat32,
  encodeFloat32ToPcm16Le,
  toTransferableBuffer,
  validatePcm16Bytes,
} from "./pcmCodec.js";

describe("pcmCodec", () => {
  it("validates even PCM16 byte lengths and rejects odd or non-byte inputs", () => {
    expect(validatePcm16Bytes(new Uint8Array([0, 0, 1, 2])).byteLength).toBe(4);
    expect(() => validatePcm16Bytes(new Uint8Array([1, 2, 3]))).toThrow(RangeError);
    expect(() => validatePcm16Bytes("abc")).toThrow(RangeError);
  });

  it("decodes aligned and unaligned little-endian PCM16 accurately to standalone Float32Array", () => {
    const samples = [0, 16384, -16384, 32767, -32768];
    const parent = new ArrayBuffer(1 + samples.length * 2 + 3);
    const dv = new DataView(parent, 1, samples.length * 2);
    samples.forEach((s, i) => dv.setInt16(i * 2, s, true));
    const unaligned = new Uint8Array(parent, 1, samples.length * 2);

    const decoded = decodePcm16LeToFloat32(unaligned);
    expect(decoded.byteOffset).toBe(0);
    expect(decoded.byteLength).toBe(decoded.buffer.byteLength);
    expect(decoded[0]).toBe(0);
    expect(decoded[1]).toBeCloseTo(0.5, 4);
    expect(decoded[2]).toBeCloseTo(-0.5, 4);
    expect(decoded[3]).toBeCloseTo(32767 / 32768, 5);
    expect(decoded[4]).toBe(-1);
  });

  it("encodes Float32 to PCM16 LE while clamping and sanitizing non-finite values", () => {
    const encoded = encodeFloat32ToPcm16Le(new Float32Array([0, 0.5, -0.5, 2.5, -3, NaN, Infinity]));
    const dv = new DataView(encoded.buffer);
    expect(dv.getInt16(0, true)).toBe(0);
    expect(dv.getInt16(2, true)).toBe(16384);
    expect(dv.getInt16(4, true)).toBe(-16384);
    expect(dv.getInt16(6, true)).toBe(32767);
    expect(dv.getInt16(8, true)).toBe(-32768);
    expect(dv.getInt16(10, true)).toBe(0);
    expect(dv.getInt16(12, true)).toBe(0);
  });

  it("toTransferableBuffer returns standalone buffer without aliasing sibling views", () => {
    const backing = new Float32Array([1, 2, 3, 4]);
    const sub = backing.subarray(1, 3);
    const copied = toTransferableBuffer(sub);
    expect(copied).not.toBe(backing.buffer);
    expect(Array.from(new Float32Array(copied))).toEqual([2, 3]);

    const full = new Float32Array([5, 6]);
    expect(toTransferableBuffer(full)).toBe(full.buffer);
  });
});

describe("LinearResampler", () => {
  it("uses identity fast path when srcRate === dstRate and produces standalone sanitized output", () => {
    const rs = new LinearResampler(24000, 24000);
    const src = new Float32Array([0.1, NaN, -0.25]);
    const out = rs.process(src);
    expect(out.buffer).not.toBe(src.buffer);
    expect(out[0]).toBeCloseTo(0.1, 6);
    expect(out[1]).toBe(0);
    expect(out[2]).toBeCloseTo(-0.25, 6);
  });

  it("initializes prevSample = input[0] on chunk 0 to eliminate onset click", () => {
    const rs = new LinearResampler(24000, 48000);
    const out = rs.process(new Float32Array([0.8, 0.8, 0.8, 0.8]));
    expect(out[0]).toBeCloseTo(0.8, 6);
    expect(out[1]).toBeCloseTo(0.8, 6);
  });

  it("maintains continuous phase across chunk boundaries for 24k->48k, 24k->44.1k, and 16k->48k", () => {
    const cases = [
      [24000, 48000, 120],
      [24000, 44100, 200],
      [16000, 48000, 160],
    ];
    for (const [srcRate, dstRate, totalIn] of cases) {
      const fullIn = new Float32Array(totalIn);
      for (let i = 0; i < totalIn; i += 1) {
        fullIn[i] = Math.sin((2 * Math.PI * 440 * i) / srcRate);
      }

      const whole = new LinearResampler(srcRate, dstRate).process(fullIn);
      const chunkedRs = new LinearResampler(srcRate, dstRate);
      const parts = [];
      for (let off = 0; off < totalIn; off += 37) {
        parts.push(chunkedRs.process(fullIn.subarray(off, Math.min(totalIn, off + 37))));
      }
      const totalLen = parts.reduce((acc, p) => acc + p.length, 0);
      const stitched = new Float32Array(totalLen);
      let cursor = 0;
      for (const p of parts) {
        stitched.set(p, cursor);
        cursor += p.length;
      }

      const minLen = Math.min(whole.length, stitched.length);
      expect(Math.abs(whole.length - stitched.length)).toBeLessThanOrEqual(1);
      for (let i = 0; i < minLen; i += 1) {
        expect(stitched[i]).toBeCloseTo(whole[i], 5);
      }
    }
  });

  it("rejects invalid sample rates and resets cleanly", () => {
    expect(() => new LinearResampler(0, 48000)).toThrow(RangeError);
    expect(() => new LinearResampler(24000, -1)).toThrow(RangeError);
    const rs = new LinearResampler(24000, 48000);
    rs.process(new Float32Array([0.5, 0.5]));
    rs.reset();
    expect(rs.hasStarted).toBe(false);
    expect(rs.pos).toBe(0);
  });
});
