import { describe, expect, it } from "vitest";
import { PCMPlaybackEngine } from "./pcmPlaybackProcessor.js";

function makeStereoOutputs(frames = 128) {
  return [[new Float32Array(frames), new Float32Array(frames)]];
}

function makeEngine(opts = {}) {
  const events = [];
  const engine = new PCMPlaybackEngine({
    sampleRate: 48000,
    prebufferMs: 20, // 960 samples
    fadeOutMs: 5, // 240 samples
    progressIntervalMs: 100, // 4800 samples
    throttleMs: 250, // 12000 samples
    postMessage: (msg) => events.push(msg),
    ...opts,
  });
  return { engine, events };
}

function pushSamples(engine, { epoch = 1, pushSeq = 1, generationId = 1, samples }) {
  const copy = new Float32Array(samples);
  engine.handleMessage({
    type: "push",
    connectionEpoch: epoch,
    pushSeq,
    generationId,
    samplesBuffer: copy.buffer,
  });
}

describe("PCMPlaybackEngine", () => {
  it("waits for 20ms prebuffer, mirrors mono to stereo, emits first_audio_played, and drains on EOS", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    expect(events[0]).toEqual({ type: "reset_ack", connectionEpoch: 1, minAcceptedGenerationId: 0 });

    const shortChunk = new Float32Array(512).fill(0.25);
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: shortChunk });
    const out = makeStereoOutputs(128);
    expect(engine.process(out, 1.0)).toBe(true);
    expect(engine.state).toBe("BUFFERING");
    expect(out[0][0][0]).toBe(0);

    // Push remaining samples to cross 960-sample prebuffer + EOS
    pushSamples(engine, { pushSeq: 2, generationId: 1, samples: new Float32Array(512).fill(0.5) });
    engine.handleMessage({ type: "eos", connectionEpoch: 1, generationId: 1 });

    // 1024 samples / 128 = 8 quanta -> drains exactly on quantum 8
    for (let q = 0; q < 8; q += 1) {
      const buf = makeStereoOutputs(128);
      expect(engine.process(buf, 1.0 + q * 0.002)).toBe(true);
      if (q === 0) {
        expect(buf[0][0][0]).toBeCloseTo(0.25, 6);
        expect(buf[0][1][0]).toBeCloseTo(0.25, 6);
      }
    }

    const first = events.find((e) => e.type === "first_audio_played");
    expect(first).toBeDefined();
    expect(first).toHaveProperty("bufferedSamples");
    expect(first).toHaveProperty("lastProcessedPushSeq", 2);
    expect(first.renderedSamples).toBe(0);

    const drained = events.find((e) => e.type === "drained");
    expect(drained).toBeDefined();
    expect(drained.generationId).toBe(1);
    expect(drained.renderedSamples).toBe(1024);
    expect(drained.bufferedSamples).toBe(0);
    expect(drained.lastProcessedPushSeq).toBe(2);
    expect(engine.state).toBe("IDLE");
  });

  it("bypasses prebuffer on short EOS reply and emits eos_noop when IDLE with zero samples", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });

    engine.handleMessage({ type: "eos", connectionEpoch: 1, generationId: 1 });
    const noop = events.find((e) => e.type === "eos_noop");
    expect(noop).toMatchObject({
      type: "eos_noop",
      generationId: 1,
      bufferedSamples: 0,
      lastProcessedPushSeq: 0,
    });
    expect(events.some((e) => e.type === "drained")).toBe(false);

    // Short 100-sample utterance with EOS plays immediately
    pushSamples(engine, { pushSeq: 1, generationId: 2, samples: new Float32Array(100).fill(0.4) });
    engine.handleMessage({ type: "eos", connectionEpoch: 1, generationId: 2 });
    const buf = makeStereoOutputs(128);
    engine.process(buf, 0.5);
    expect(buf[0][0][0]).toBeCloseTo(0.4, 6);
    expect(buf[0][0][100]).toBe(0);
    expect(events.some((e) => e.type === "drained" && e.generationId === 2)).toBe(true);
  });

  it("outputs silence on underrun without returning false and throttles underrun events", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: new Float32Array(1000).fill(0.3) });

    // Drain 1000 samples across 8 quanta, then run 10 more empty quanta
    for (let q = 0; q < 20; q += 1) {
      expect(engine.process(makeStereoOutputs(128), q * 0.002)).toBe(true);
    }
    expect(engine.state).toBe("PLAYING");
    expect(engine.underrunCount).toBeGreaterThan(1);
    const underrunEvents = events.filter((e) => e.type === "underrun");
    expect(underrunEvents.length).toBe(1);
  });

  it("performs synchronous flush with 5ms fade ramp, smooth mid-ramp second flush, and Turn N+1 handoff", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: new Float32Array(2000).fill(0.8) });
    engine.process(makeStereoOutputs(128), 0.1);
    expect(engine.state).toBe("PLAYING");

    // First non-immediate flush enters RAMPING_DOWN (240 samples @ 48kHz)
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      reason: "vad_barge_in",
      immediate: false,
    });
    expect(engine.state).toBe("RAMPING_DOWN");
    expect(engine.bufferedSamples).toBe(0);
    expect(engine.currentGenRenderedSamples).toBe(0);

    // Render 128 samples (halfway through 240-sample ramp -> ~0.373)
    const ramp1 = makeStereoOutputs(128);
    engine.process(ramp1, 0.11);
    expect(ramp1[0][0][0]).toBeCloseTo(0.8, 4);
    expect(ramp1[0][0][127]).toBeLessThan(0.45);
    expect(ramp1[0][0][127]).toBeGreaterThan(0.3);
    expect(engine.state).toBe("RAMPING_DOWN");

    // Second non-immediate flush mid-ramp restarts smoothly from current interpolated sample (no snap to 0 or 0.8!)
    const expectedCurrent = 0.8 * (112 / 240);
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 3,
      cancelledGenerationId: 2,
      reason: "user_stop",
      immediate: false,
    });
    expect(engine.state).toBe("RAMPING_DOWN");
    expect(engine.rampStartSample).toBeCloseTo(expectedCurrent, 5);
    expect(engine.remainingRampSamples).toBe(240);

    // Superseded first flush emitted with rampCompleted: false
    const superseded = events.find(
      (e) => e.type === "flushed" && e.cancelledGenerationId === 1 && e.rampCompleted === false
    );
    expect(superseded).toBeDefined();

    // Push Turn N+1 (gen=3 >= 3) while RAMPING_DOWN -> plays right after fade tail!
    pushSamples(engine, { pushSeq: 2, generationId: 3, samples: new Float32Array(1200).fill(-0.5) });
    const ramp2 = makeStereoOutputs(128);
    engine.process(ramp2, 0.12);
    expect(ramp2[0][0][0]).toBeCloseTo(expectedCurrent, 4);

    const finishRampAndStart = makeStereoOutputs(128);
    engine.process(finishRampAndStart, 0.13);
    // Sample 111 is end of ramp, sample 112 is first sample of gen=3
    expect(finishRampAndStart[0][0][112]).toBeCloseTo(-0.5, 4);

    const finalFlushed = events.find(
      (e) => e.type === "flushed" && e.cancelledGenerationId === 2 && e.rampCompleted === true
    );
    expect(finalFlushed).toBeDefined();
    expect(finalFlushed.bufferedSamples).toBeGreaterThan(0);
    expect(finalFlushed.lastProcessedPushSeq).toBe(2);
  });

  it("handles immediate flush when suspended and always sends push_ack with credit fields on stale/overflow", () => {
    const { engine, events } = makeEngine({ ringBufferSeconds: 0.01 }); // 480 samples
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 2 });

    // Stale generation push
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: new Float32Array(64).fill(0.1) });
    expect(events.at(-1)).toMatchObject({
      type: "push_ack",
      pushSeq: 1,
      acceptedSamples: 0,
      droppedSamples: 64,
      bufferedSamples: 0,
      lastProcessedPushSeq: 1,
      rejectedReason: "stale_generation",
    });

    // Invalid payload push
    engine.handleMessage({
      type: "push",
      connectionEpoch: 1,
      pushSeq: 2,
      generationId: 2,
      samplesBuffer: new ArrayBuffer(3),
    });
    expect(events.at(-1)).toMatchObject({
      type: "push_ack",
      pushSeq: 2,
      rejectedReason: "invalid_samples",
      bufferedSamples: 0,
      lastProcessedPushSeq: 2,
    });

    // Overflow push (600 > 480 ring)
    pushSamples(engine, { pushSeq: 3, generationId: 2, samples: new Float32Array(600).fill(0.2) });
    const overflowAck = events.find((e) => e.type === "push_ack" && e.pushSeq === 3);
    expect(overflowAck).toMatchObject({
      acceptedSamples: 480,
      droppedSamples: 120,
      bufferedSamples: 480,
      lastProcessedPushSeq: 3,
      rejectedReason: "overflow",
    });
    expect(events.some((e) => e.type === "overflow")).toBe(true);

    // Immediate flush
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 3,
      cancelledGenerationId: 2,
      reason: "context_suspended",
      immediate: true,
    });
    expect(engine.state).toBe("IDLE");
    expect(engine.bufferedSamples).toBe(0);
    expect(events.at(-1)).toMatchObject({
      type: "flushed",
      cancelledGenerationId: 2,
      rampCompleted: true,
      bufferedSamples: 0,
      lastProcessedPushSeq: 3,
    });

    // Wrong epoch ignored, shutdown returns false
    engine.handleMessage({ type: "flush", connectionEpoch: 99, minAcceptedGenerationId: 50 });
    expect(engine.minAcceptedGenerationId).toBe(3);
    engine.handleMessage({ type: "shutdown", connectionEpoch: 1 });
    expect(engine.process(makeStereoOutputs(128), 1.0)).toBe(false);
  });

  it("M26-AUD-H2/M4 regression: duplicate flush is a no-op during Turn N+1 playback and immediate flush preserves buffered Turn N+1", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: new Float32Array(1200).fill(0.5) });
    engine.process(makeStereoOutputs(128), 0.01);
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    // Duplicate flush with identical cancelledGenerationId/minAccepted mid-ramp is ignored
    const beforeCount = events.filter((e) => e.type === "flushed").length;
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    expect(events.filter((e) => e.type === "flushed").length).toBe(beforeCount);

    // Push Turn N+1 (gen=3) during ramp, then send immediate: true (suspended context) -> Turn N+1 stays buffered!
    pushSamples(engine, { pushSeq: 2, generationId: 3, samples: new Float32Array(1200).fill(-0.3) });
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: true,
    });
    expect(engine.state).toBe("PLAYING");
    expect(engine.bufferedSamples).toBe(1200);
    const buf = makeStereoOutputs(128);
    engine.process(buf, 0.02);
    expect(buf[0][0][0]).toBeCloseTo(-0.3, 5);

    // Duplicate/stale flush(min=2, cancelled=1) while gen=3 plays must be a strict no-op
    const flushedBefore = events.filter((e) => e.type === "flushed").length;
    const renderedBefore = engine.currentGenRenderedSamples;
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    expect(engine.state).toBe("PLAYING");
    expect(engine.currentGenRenderedSamples).toBe(renderedBefore);
    expect(events.filter((e) => e.type === "flushed").length).toBe(flushedBefore);
  });

  it("M26-AUD-L7 regression: emits eos_noop when EOS arrives in BUFFERING with 0 samples", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    engine.state = "BUFFERING";
    engine.activeGenerationId = 4;
    engine.bufferedSamples = 0;
    engine.handleMessage({ type: "eos", connectionEpoch: 1, generationId: 4 });
    engine.process(makeStereoOutputs(128), 0.1);
    expect(events.some((e) => e.type === "eos_noop" && e.generationId === 4)).toBe(true);
    expect(engine.state).toBe("IDLE");
  });

  it("plan-review polish: mid-ramp immediate flush preserves pendingFlushMeta.renderedSamples", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: new Float32Array(1200).fill(0.5) });
    engine.process(makeStereoOutputs(128), 0.01);
    expect(engine.currentGenRenderedSamples).toBe(128);

    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    expect(engine.state).toBe("RAMPING_DOWN");
    expect(engine.pendingFlushMeta.renderedSamples).toBe(128);

    // Turn N+1 (gen=3) arrives during ramp, then context suspends sending immediate: true
    pushSamples(engine, { pushSeq: 2, generationId: 3, samples: new Float32Array(1200).fill(-0.25) });
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: true,
    });
    const flushedEvents = events.filter((e) => e.type === "flushed");
    expect(flushedEvents).toHaveLength(1);
    expect(flushedEvents[0]).toMatchObject({
      cancelledGenerationId: 1,
      minAcceptedGenerationId: 2,
      renderedSamples: 128,
      rampCompleted: true,
    });
    expect(engine.state).toBe("PLAYING");
    expect(engine.activeGenerationId).toBe(3);
    expect(engine.bufferedSamples).toBe(1200);
  });

  it("plan-review polish: late flush(min=2, cancelled=1) while activeGenerationId=3 plays advances fence only", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(engine, { pushSeq: 1, generationId: 3, samples: new Float32Array(1200).fill(0.4) });
    engine.process(makeStereoOutputs(128), 0.01);
    expect(engine.state).toBe("PLAYING");
    expect(engine.minAcceptedGenerationId).toBe(0);
    expect(engine.currentGenRenderedSamples).toBe(128);

    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    expect(engine.minAcceptedGenerationId).toBe(2);
    expect(engine.state).toBe("PLAYING");
    expect(engine.activeGenerationId).toBe(3);
    expect(engine.currentGenRenderedSamples).toBe(128);
    expect(events.filter((e) => e.type === "flushed")).toHaveLength(0);
  });

  it("M26-FA-M4: fenceOnly flush advances fence silently while IDLE or PLAYING without emitting flushed", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
      fenceOnly: true,
    });
    expect(engine.minAcceptedGenerationId).toBe(2);
    expect(engine.state).toBe("IDLE");
    expect(events.filter((e) => e.type === "flushed")).toHaveLength(0);

    pushSamples(engine, { pushSeq: 1, generationId: 4, samples: new Float32Array(1200).fill(0.3) });
    engine.process(makeStereoOutputs(128), 0.01);
    expect(engine.state).toBe("PLAYING");
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 3,
      cancelledGenerationId: 2,
      immediate: false,
      fenceOnly: true,
    });
    expect(engine.minAcceptedGenerationId).toBe(3);
    expect(engine.state).toBe("PLAYING");
    expect(engine.activeGenerationId).toBe(4);
    expect(events.filter((e) => e.type === "flushed")).toHaveLength(0);
  });

  it("M26-FA-L4: immediate flush while already IDLE with no fence advance or pending flush emits no duplicate flushed", () => {
    const { engine, events } = makeEngine();
    engine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(engine, { pushSeq: 1, generationId: 1, samples: new Float32Array(1200).fill(0.5) });
    engine.process(makeStereoOutputs(128), 0.01);
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    // Drain the 5 ms ramp to IDLE
    for (let i = 0; i < 4; i += 1) {
      engine.process(makeStereoOutputs(128), 0.02 + i * 0.003);
    }
    expect(engine.state).toBe("IDLE");
    expect(events.filter((e) => e.type === "flushed")).toHaveLength(1);

    // Context suspends immediately after ramp finished -> duplicate immediate flush
    engine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: true,
    });
    expect(events.filter((e) => e.type === "flushed")).toHaveLength(1);
  });

  it("M32-CONC-04 / M26-PR-L1: fenceOnly clearing stale PLAYING and BUFFERING generations resets full state without flushed event", () => {
    // 1. Stale PLAYING generation
    const { engine: playingEngine, events: playingEvents } = makeEngine();
    playingEngine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(playingEngine, {
      pushSeq: 1,
      generationId: 1,
      samples: new Float32Array(1200).fill(0.4),
    });
    playingEngine.handleMessage({ type: "eos", connectionEpoch: 1, generationId: 1 });
    playingEngine.process(makeStereoOutputs(128), 0.01);
    expect(playingEngine.state).toBe("PLAYING");
    expect(playingEngine.activeGenerationId).toBe(1);
    expect(playingEngine.firstAudioPosted).toBe(true);
    expect(playingEngine.currentGenRenderedSamples).toBeGreaterThan(0);
    expect(playingEngine.eosReceived).toBe(true);

    playingEngine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
      fenceOnly: true,
    });
    expect(playingEngine.state).toBe("IDLE");
    expect(playingEngine.activeGenerationId).toBe(0);
    expect(playingEngine.currentGenRenderedSamples).toBe(0);
    expect(playingEngine.eosReceived).toBe(false);
    expect(playingEngine.lastOutputSample).toBe(0);
    expect(playingEngine.firstAudioPosted).toBe(false);
    expect(playingEngine.pendingFlushMeta).toBeNull();
    expect(playingEngine.rampStartSample).toBe(0);
    expect(playingEngine.remainingRampSamples).toBe(0);
    expect(playingEvents.filter((e) => e.type === "flushed")).toHaveLength(0);

    // 2. Stale BUFFERING generation
    const { engine: bufferingEngine, events: bufferingEvents } = makeEngine();
    bufferingEngine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(bufferingEngine, {
      pushSeq: 1,
      generationId: 2,
      samples: new Float32Array(64).fill(0.25),
    });
    expect(bufferingEngine.state).toBe("BUFFERING");
    expect(bufferingEngine.activeGenerationId).toBe(2);

    bufferingEngine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 3,
      cancelledGenerationId: 2,
      immediate: false,
      fenceOnly: true,
    });
    expect(bufferingEngine.state).toBe("IDLE");
    expect(bufferingEngine.activeGenerationId).toBe(0);
    expect(bufferingEngine.currentGenRenderedSamples).toBe(0);
    expect(bufferingEngine.eosReceived).toBe(false);
    expect(bufferingEngine.lastOutputSample).toBe(0);
    expect(bufferingEngine.firstAudioPosted).toBe(false);
    expect(bufferingEngine.pendingFlushMeta).toBeNull();
    expect(bufferingEngine.rampStartSample).toBe(0);
    expect(bufferingEngine.remainingRampSamples).toBe(0);
    expect(bufferingEvents.filter((e) => e.type === "flushed")).toHaveLength(0);

    // 3. M32-G2-H1 / M32-G3-M1: Gen 1 RAMPING_DOWN + stale Gen 2 push + fenceOnly(min=3)
    const { engine: rampEngine, events: rampEvents } = makeEngine();
    rampEngine.handleMessage({ type: "reset", connectionEpoch: 1, initialGenerationId: 0 });
    pushSamples(rampEngine, {
      pushSeq: 1,
      generationId: 1,
      samples: new Float32Array(1200).fill(0.4),
    });
    rampEngine.process(makeStereoOutputs(128), 0.01);
    expect(rampEngine.state).toBe("PLAYING");
    rampEngine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 2,
      cancelledGenerationId: 1,
      immediate: false,
    });
    expect(rampEngine.state).toBe("RAMPING_DOWN");
    expect(rampEngine.rampStartSample).toBeGreaterThan(0);
    expect(rampEngine.remainingRampSamples).toBeGreaterThan(0);
    expect(rampEngine.pendingFlushMeta).not.toBeNull();

    // Push stale Gen 2 audio while Gen 1 is ramping down
    pushSamples(rampEngine, {
      pushSeq: 2,
      generationId: 2,
      samples: new Float32Array(128).fill(0.3),
    });
    expect(rampEngine.activeGenerationId).toBe(2);

    // fenceOnly advancing fence to 3 evicts Gen 2 ring but lets Gen 1 ramp-down finish smoothly
    rampEngine.handleMessage({
      type: "flush",
      connectionEpoch: 1,
      minAcceptedGenerationId: 3,
      cancelledGenerationId: 2,
      immediate: false,
      fenceOnly: true,
    });
    expect(rampEngine.activeGenerationId).toBe(0);
    expect(rampEngine.bufferedSamples).toBe(0);
    expect(rampEngine.minAcceptedGenerationId).toBe(3);
    expect(rampEngine.state).toBe("RAMPING_DOWN");
    expect(rampEngine.pendingFlushMeta).not.toBeNull();

    // Finish Gen 1 ramp-down -> IDLE, real ramp fields zeroed, exactly 1 flushed event
    for (let i = 0; i < 4; i += 1) {
      rampEngine.process(makeStereoOutputs(128), 0.02 + i * 0.003);
    }
    expect(rampEngine.state).toBe("IDLE");
    expect(rampEngine.rampStartSample).toBe(0);
    expect(rampEngine.remainingRampSamples).toBe(0);
    expect(rampEngine.pendingFlushMeta).toBeNull();
    expect(rampEvents.filter((e) => e.type === "flushed")).toHaveLength(1);

    // Subsequent accepted Gen 3 plays cleanly
    pushSamples(rampEngine, {
      pushSeq: 3,
      generationId: 3,
      samples: new Float32Array(1200).fill(0.5),
    });
    const out3 = makeStereoOutputs(128);
    rampEngine.process(out3, 0.05);
    expect(rampEngine.state).toBe("PLAYING");
    expect(rampEngine.activeGenerationId).toBe(3);
    expect(out3[0][0][0]).toBeCloseTo(0.5, 5);
  });
});
