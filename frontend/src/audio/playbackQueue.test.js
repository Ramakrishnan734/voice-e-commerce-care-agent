import { describe, expect, it } from "vitest";
import {
  CODEC_MP3,
  CODEC_PCM_S16LE_24K,
  FLAG_EOS,
} from "../streaming/protocol.js";
import { AudioPlaybackQueue } from "./playbackQueue.js";

function makeFrame({ generationId = 1, seq = 1, bytes = 960, flags = 0, codec = CODEC_PCM_S16LE_24K } = {}) {
  return {
    version: 2,
    frameType: 2,
    codec,
    flags,
    generationId,
    seq,
    tsMs: seq * 20,
    payload: new Uint8Array(bytes),
  };
}

describe("AudioPlaybackQueue", () => {
  it("preserves FIFO ordering, drops dup/out-of-order seq, and rejects MP3 frames", () => {
    const q = new AudioPlaybackQueue();
    expect(q.enqueue(makeFrame({ seq: 1, bytes: 100 })).accepted).toBe(true);
    expect(q.enqueue(makeFrame({ seq: 1, bytes: 100 })).reason).toBe("out_of_order");
    expect(q.enqueue(makeFrame({ seq: 3, bytes: 200 })).accepted).toBe(true);
    expect(q.enqueue(makeFrame({ seq: 2, bytes: 150 })).reason).toBe("out_of_order");
    expect(q.enqueue(makeFrame({ seq: 4, bytes: 50, codec: CODEC_MP3 })).reason).toBe("mp3_codec");

    expect(q.queuedChunks).toBe(2);
    expect(q.queuedBytes).toBe(300);
    expect(q.dequeue().seq).toBe(1);
    expect(q.dequeue().seq).toBe(3);
    expect(q.seqTracker.droppedCount).toBe(1);
    expect(q.seqTracker.outOfOrderCount).toBe(2);
  });

  it("enforces maxChunks/maxBytes cap, marks truncation, and ALWAYS appends FLAG_EOS at FIFO tail", () => {
    const q = new AudioPlaybackQueue({ maxChunks: 2, maxBytes: 1000 });
    expect(q.enqueue(makeFrame({ seq: 1, bytes: 400 })).accepted).toBe(true);
    expect(q.enqueue(makeFrame({ seq: 2, bytes: 400 })).accepted).toBe(true);

    // 3rd audio chunk dropped on cap
    const drop = q.enqueue(makeFrame({ seq: 3, bytes: 400 }));
    expect(drop.accepted).toBe(false);
    expect(drop.reason).toBe("overflow");
    expect(q.isGenerationTruncated(1)).toBe(true);

    // FLAG_EOS bypasses cap ONLY to append at strict FIFO tail
    const eos = q.enqueue(makeFrame({ seq: 4, bytes: 0, flags: FLAG_EOS }));
    expect(eos.accepted).toBe(true);
    expect(q.dequeue().seq).toBe(1);
    expect(q.dequeue().seq).toBe(2);
    expect(q.dequeue()).toMatchObject({ kind: "eos", generationId: 1 });
  });

  it("runs race-free pushSeq credit ledger immune to missing/NaN fields", () => {
    const q = new AudioPlaybackQueue({ outputSampleRate: 1000, highWatermarkSeconds: 6 }); // watermark 6000
    q.enqueue(makeFrame({ seq: 1, bytes: 100 }));
    const s1 = q.recordPush(4000);
    const s2 = q.recordPush(3000);
    expect(q.estimatedWorkletSamples).toBe(7000);
    expect(q.canDispatchNext()).toBe(false);

    // Undefined fields must never produce NaN
    expect(Number.isNaN(q.reconcileWorkletReport({}))).toBe(false);
    expect(q.estimatedWorkletSamples).toBe(7000);

    // Ack seq 1 with buffered=3500 -> remaining inFlight is s2 (3000) -> total 6500
    expect(q.reconcileWorkletReport({ lastProcessedPushSeq: s1, bufferedSamples: 3500 })).toBe(6500);
    expect(q.canDispatchNext()).toBe(false);

    // Ack seq 2 with buffered=2000 -> total 2000 < 6000 -> resumes dispatch
    expect(q.reconcileWorkletReport({ lastProcessedPushSeq: s2, bufferedSamples: 2000 })).toBe(2000);
    expect(q.canDispatchNext()).toBe(true);
  });

  it("implements M25 D3 fencing, implicit forward generation advance, and full epoch reset", () => {
    const q = new AudioPlaybackQueue();
    q.enqueue(makeFrame({ generationId: 1, seq: 1, bytes: 100 }));
    q.recordPush(500);

    // VAD barge-in: cancelled=1, active=2 -> minAccepted=2
    const fenced = q.fence({ cancelledGenerationId: 1, activeGenerationId: 2 });
    expect(fenced.minAcceptedGenerationId).toBe(2);
    expect(fenced.purgedItems).toBe(1);
    expect(q.estimatedWorkletSamples).toBe(0);
    expect(q.enqueue(makeFrame({ generationId: 1, seq: 2, bytes: 100 })).reason).toBe("stale_generation");

    // Turn N+1 arrives on gen=3 -> implicit advance on gen=5 purges gen=3
    expect(q.enqueue(makeFrame({ generationId: 3, seq: 3, bytes: 100 })).accepted).toBe(true);
    const adv = q.enqueue(makeFrame({ generationId: 5, seq: 4, bytes: 100 }));
    expect(adv.implicitAdvanceFrom).toBe(3);
    expect(q.queuedChunks).toBe(1);

    q.resetEpoch(2, 0);
    expect(q.connectionEpoch).toBe(2);
    expect(q.queuedChunks).toBe(0);
    expect(q.seqTracker.expectedSeq).toBe(1);
    expect(q.minAcceptedGenerationId).toBe(0);
  });
});
