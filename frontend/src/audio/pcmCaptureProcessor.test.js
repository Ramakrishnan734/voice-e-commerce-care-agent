import { describe, expect, it } from "vitest";
import { PCMCaptureEngine } from "./pcmCaptureProcessor.js";

function feedSine(engine, { inputSampleRate, freqHz, numSamples, channels = 1, amp = 0.5 }) {
  const frames = [];
  const levels = [];
  let offset = 0;
  const origPost = engine.postMessage;
  engine.postMessage = (msg) => {
    if (msg.type === "frame") frames.push(msg.samplesBuffer);
    if (msg.type === "level") levels.push(msg.rms);
    origPost(msg);
  };

  while (offset < numSamples) {
    const block = Math.min(128, numSamples - offset);
    const chArrays = [];
    for (let ch = 0; ch < channels; ch += 1) {
      const arr = new Float32Array(block);
      for (let i = 0; i < block; i += 1) {
        arr[i] = amp * Math.sin((2 * Math.PI * freqHz * (offset + i)) / inputSampleRate);
      }
      chArrays.push(arr);
    }
    expect(engine.process([chArrays])).toBe(true);
    offset += block;
  }

  return { frames, levels };
}

function bufferRms(arrayBuffer) {
  const dv = new DataView(arrayBuffer);
  let sumSq = 0;
  const n = arrayBuffer.byteLength / 2;
  for (let i = 0; i < n; i += 1) {
    const s = dv.getInt16(i * 2, true) / 32768;
    sumSq += s * s;
  }
  return Math.sqrt(sumSq / n);
}

describe("PCMCaptureEngine", () => {
  it("downmixes stereo, sanitizes non-finite values, and emits exact 512-sample standalone 1024 B frames", () => {
    const emitted = [];
    const engine = new PCMCaptureEngine({
      inputSampleRate: 16000,
      targetSampleRate: 16000,
      frameSamples: 512,
      connectionEpoch: 2,
      postMessage: (msg) => emitted.push(msg),
    });

    for (let q = 0; q < 4; q += 1) {
      const left = new Float32Array(128).fill(0.5);
      const right = new Float32Array(128).fill(-0.1);
      if (q === 0) {
        left[0] = NaN;
        right[0] = Infinity;
      }
      expect(engine.process([[left, right]])).toBe(true);
    }

    const frames = emitted.filter((m) => m.type === "frame");
    expect(frames.length).toBe(1);
    expect(frames[0].connectionEpoch).toBe(2);
    expect(frames[0].samplesBuffer).toBeInstanceOf(ArrayBuffer);
    expect(frames[0].samplesBuffer.byteLength).toBe(1024);

    const dv = new DataView(frames[0].samplesBuffer);
    // Sample 0: (0 + 0) / 2 = 0
    expect(dv.getInt16(0, true)).toBe(0);
    // Sample 1: (0.5 - 0.1) / 2 = 0.2 -> ~6553
    expect(dv.getInt16(2, true)).toBeCloseTo(6553, -1);
  });

  it("applies 7.2 kHz Butterworth low-pass filter attenuating 12 kHz relative to 1 kHz passband at 48 kHz", () => {
    const passEngine = new PCMCaptureEngine({ inputSampleRate: 48000, targetSampleRate: 16000, lowPassHz: 7200 });
    const pass = feedSine(passEngine, { inputSampleRate: 48000, freqHz: 1000, numSamples: 4800 });

    const stopEngine = new PCMCaptureEngine({ inputSampleRate: 48000, targetSampleRate: 16000, lowPassHz: 7200 });
    const stop = feedSine(stopEngine, { inputSampleRate: 48000, freqHz: 12000, numSamples: 4800 });

    expect(pass.frames.length).toBeGreaterThanOrEqual(2);
    expect(stop.frames.length).toBeGreaterThanOrEqual(2);
    const passRms = bufferRms(pass.frames.at(-1));
    const stopRms = bufferRms(stop.frames.at(-1));
    expect(passRms).toBeGreaterThan(0.25);
    expect(stopRms).toBeLessThan(passRms * 0.45);
  });

  it("resamples 44.1 kHz cleanly to 16 kHz frames", () => {
    const engine = new PCMCaptureEngine({ inputSampleRate: 44100, targetSampleRate: 16000 });
    const { frames } = feedSine(engine, { inputSampleRate: 44100, freqHz: 440, numSamples: 4410 });
    expect(frames.length).toBeGreaterThanOrEqual(3);
    for (const buf of frames) {
      expect(buf.byteLength).toBe(1024);
    }
  });

  it("zero-pads partial tail on audio_input_end flush, discards tail on mute/cancel, and stops on shutdown", () => {
    const emitted = [];
    const engine = new PCMCaptureEngine({
      inputSampleRate: 16000,
      targetSampleRate: 16000,
      frameSamples: 512,
      connectionEpoch: 1,
      postMessage: (msg) => emitted.push(msg),
    });

    engine.process([[new Float32Array(200).fill(0.25)]]);
    engine.handleMessage({ type: "flush", connectionEpoch: 1, reason: "audio_input_end" });
    const padded = emitted.filter((m) => m.type === "frame");
    expect(padded.length).toBe(1);
    const dv = new DataView(padded[0].samplesBuffer);
    expect(dv.getInt16(0, true)).toBeGreaterThan(8000);
    expect(dv.getInt16(200 * 2, true)).toBe(0);
    expect(dv.getInt16(511 * 2, true)).toBe(0);

    // Mute discard
    engine.process([[new Float32Array(200).fill(0.25)]]);
    engine.handleMessage({ type: "flush", connectionEpoch: 1, reason: "mute" });
    expect(emitted.filter((m) => m.type === "frame").length).toBe(1);

    // Shutdown returns false
    engine.handleMessage({ type: "shutdown", connectionEpoch: 1 });
    expect(engine.process([[new Float32Array(128).fill(0.1)]])).toBe(false);
  });

  it("M26-AUD-L5/L7 regression: clamps extreme finite floats without poisoning biquad, emits flush_ack/level, and honors config/set_enabled", () => {
    const emitted = [];
    const engine = new PCMCaptureEngine({
      inputSampleRate: 48000,
      targetSampleRate: 16000,
      connectionEpoch: 1,
      postMessage: (msg) => emitted.push(msg),
    });

    const extreme = new Float32Array(128).fill(1e308);
    expect(engine.process([[extreme]])).toBe(true);
    expect(Number.isFinite(engine.z1)).toBe(true);
    expect(Number.isFinite(engine.z2)).toBe(true);

    // Feed enough blocks to emit level message (~4800 samples)
    feedSine(engine, { inputSampleRate: 48000, freqHz: 440, numSamples: 5000 });
    expect(emitted.some((m) => m.type === "level" && Number.isFinite(m.rms))).toBe(true);

    // flush_ack emitted for both audio_input_end and cancel
    engine.handleMessage({ type: "flush", connectionEpoch: 1, reason: "audio_input_end" });
    expect(emitted.some((m) => m.type === "flush_ack" && m.reason === "audio_input_end")).toBe(true);

    // set_enabled(false) suppresses frames and config updates epoch
    engine.handleMessage({ type: "set_enabled", connectionEpoch: 1, enabled: false });
    const countBefore = emitted.filter((m) => m.type === "frame").length;
    engine.process([[new Float32Array(128).fill(0.5)]]);
    expect(emitted.filter((m) => m.type === "frame").length).toBe(countBefore);

    engine.handleMessage({ type: "config", connectionEpoch: 3, enabled: true, targetSampleRate: 16000, frameSamples: 256 });
    expect(engine.connectionEpoch).toBe(3);
    expect(engine.frameSamples).toBe(256);
  });

  it("M26-FA-L5: atomic disableAfterFlush flushes tail, echoes flushSeq, disables engine, and emits zero subsequent frames", () => {
    const emitted = [];
    const engine = new PCMCaptureEngine({
      inputSampleRate: 16000,
      targetSampleRate: 16000,
      connectionEpoch: 1,
      postMessage: (msg) => emitted.push(msg),
    });

    // Partial tail (200 samples < 512 frameSamples)
    engine.process([[new Float32Array(200).fill(0.25)]]);
    expect(emitted.filter((m) => m.type === "frame")).toHaveLength(0);

    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      reason: "audio_input_end",
      disableAfterFlush: true,
      flushSeq: 7,
    });
    expect(engine.enabled).toBe(false);
    expect(emitted.filter((m) => m.type === "frame")).toHaveLength(1);
    expect(emitted.find((m) => m.type === "flush_ack")).toMatchObject({
      type: "flush_ack",
      connectionEpoch: 1,
      reason: "audio_input_end",
      flushSeq: 7,
    });

    // Subsequent audio quanta after atomic disable emit zero frames
    engine.process([[new Float32Array(1024).fill(0.5)]]);
    expect(emitted.filter((m) => m.type === "frame")).toHaveLength(1);
  });
});
