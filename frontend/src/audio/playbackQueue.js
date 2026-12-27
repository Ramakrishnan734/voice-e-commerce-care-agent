/**
 * Bounded main-thread playback staging queue with M25 double fencing,
 * strict FIFO-tail FLAG_EOS ordering, and race-free pushSeq credit ledger
 * (§8, §8.1, §9).
 */

import {
  CODEC_MP3,
  FLAG_EOS,
  SequenceTracker,
  codecToSampleRate,
} from "../streaming/protocol.js";

export const DEFAULT_MAX_CHUNKS = 2048;
export const DEFAULT_MAX_BYTES = 4 * 1024 * 1024; // 4 MiB (~87.4 s @ 24 kHz PCM16)
export const DEFAULT_HIGH_WATERMARK_SECONDS = 6;

export class AudioPlaybackQueue {
  constructor(options = {}) {
    this.maxChunks = options.maxChunks ?? DEFAULT_MAX_CHUNKS;
    this.maxBytes = options.maxBytes ?? DEFAULT_MAX_BYTES;
    this.highWatermarkSeconds = options.highWatermarkSeconds ?? DEFAULT_HIGH_WATERMARK_SECONDS;
    this.outputSampleRate = options.outputSampleRate ?? 48000;

    this.seqTracker = new SequenceTracker();
    this.items = [];
    this.queuedChunks = 0;
    this.queuedBytes = 0;

    this.connectionEpoch = 0;
    this.minAcceptedGenerationId = 0;
    this.activeGenerationId = 0;

    this.nextPushSeq = 0;
    this.inFlightPushes = new Map();
    this.inFlightSamples = 0;
    this.workletBufferedSamples = 0;

    this.staleDroppedChunks = 0;
    this.overflowDroppedChunks = 0;
    this.overflowDroppedBytes = 0;
    this.overflowTruncatedGenerations = new Set();
  }

  setOutputSampleRate(sampleRate) {
    if (typeof sampleRate === "number" && Number.isFinite(sampleRate) && sampleRate > 0) {
      this.outputSampleRate = sampleRate;
    }
  }

  get highWatermarkSamples() {
    return Math.round(this.outputSampleRate * this.highWatermarkSeconds);
  }

  get estimatedWorkletSamples() {
    return this.workletBufferedSamples + this.inFlightSamples;
  }

  _purgeBelow(minGen) {
    if (this.items.length === 0) return 0;
    let purged = 0;
    const kept = [];
    let bytes = 0;
    let chunks = 0;
    for (let i = 0; i < this.items.length; i += 1) {
      const item = this.items[i];
      if (item.generationId < minGen) {
        purged += 1;
      } else {
        kept.push(item);
        if (item.kind === "audio") {
          chunks += 1;
          bytes += item.payload.byteLength;
        }
      }
    }
    this.items = kept;
    this.queuedChunks = chunks;
    this.queuedBytes = bytes;
    return purged;
  }

  _evictGenerationSets(minGen) {
    for (const genId of this.overflowTruncatedGenerations) {
      if (genId < minGen) {
        this.overflowTruncatedGenerations.delete(genId);
      }
    }
  }

  _clearCreditLedger() {
    this.inFlightPushes.clear();
    this.inFlightSamples = 0;
    this.workletBufferedSamples = 0;
  }

  enqueue(frame) {
    if (!frame || typeof frame !== "object") {
      return { accepted: false, reason: "invalid_frame" };
    }

    const genId = frame.generationId;
    if (!Number.isInteger(genId) || genId < 1 || genId < this.minAcceptedGenerationId) {
      this.staleDroppedChunks += 1;
      return { accepted: false, reason: "stale_generation" };
    }

    if (!this.seqTracker.observe(frame.seq)) {
      return { accepted: false, reason: "out_of_order" };
    }

    if (frame.codec === CODEC_MP3) {
      return { accepted: false, reason: "mp3_codec" };
    }

    const sampleRate = codecToSampleRate(frame.codec);
    if (sampleRate === null) {
      return { accepted: false, reason: "invalid_codec" };
    }

    let implicitAdvanceFrom = null;
    if (genId > this.activeGenerationId) {
      if (this.activeGenerationId > 0) {
        implicitAdvanceFrom = this.activeGenerationId;
        this._purgeBelow(genId);
        this._clearCreditLedger();
      }
      this.activeGenerationId = genId;
    } else if (genId < this.activeGenerationId) {
      this.staleDroppedChunks += 1;
      return { accepted: false, reason: "stale_generation" };
    }

    const hasEos = (frame.flags & FLAG_EOS) !== 0;
    const payload = frame.payload instanceof Uint8Array ? frame.payload : new Uint8Array(0);
    let overflowed = false;

    if (payload.byteLength > 0) {
      if (
        this.queuedChunks >= this.maxChunks ||
        this.queuedBytes + payload.byteLength > this.maxBytes
      ) {
        this.overflowDroppedChunks += 1;
        this.overflowDroppedBytes += payload.byteLength;
        this.overflowTruncatedGenerations.add(genId);
        overflowed = true;
      } else {
        this.items.push({
          kind: "audio",
          generationId: genId,
          codec: frame.codec,
          sampleRate,
          seq: frame.seq,
          flags: frame.flags,
          payload: payload.slice(),
        });
        this.queuedChunks += 1;
        this.queuedBytes += payload.byteLength;
      }
    }

    // Strict FIFO-tail FLAG_EOS preservation: bypasses caps ONLY to append at tail.
    if (hasEos) {
      this.items.push({
        kind: "eos",
        generationId: genId,
        seq: frame.seq,
      });
    }

    if (overflowed && !hasEos) {
      return {
        accepted: false,
        reason: "overflow",
        overflowed: true,
        implicitAdvanceFrom,
      };
    }

    return {
      accepted: true,
      overflowed,
      hasEos,
      implicitAdvanceFrom,
    };
  }

  enqueueEos(generationId) {
    if (!Number.isInteger(generationId) || generationId < 1 || generationId < this.minAcceptedGenerationId) {
      return false;
    }
    if (generationId < this.activeGenerationId) {
      return false;
    }
    this.items.push({
      kind: "eos",
      generationId,
      seq: 0,
    });
    return true;
  }

  peek() {
    return this.items.length > 0 ? this.items[0] : null;
  }

  dequeue() {
    if (this.items.length === 0) return null;
    const item = this.items.shift();
    if (item.kind === "audio") {
      this.queuedChunks -= 1;
      this.queuedBytes -= item.payload.byteLength;
    }
    return item;
  }

  canDispatchNext() {
    if (this.items.length === 0) return false;
    if (this.items[0].kind === "eos") return true;
    return this.estimatedWorkletSamples < this.highWatermarkSamples;
  }

  recordPush(sampleCount) {
    const count =
      typeof sampleCount === "number" && Number.isFinite(sampleCount) && sampleCount >= 0
        ? Math.floor(sampleCount)
        : 0;
    this.nextPushSeq += 1;
    const pushSeq = this.nextPushSeq;
    this.inFlightPushes.set(pushSeq, count);
    this.inFlightSamples += count;
    return pushSeq;
  }

  /**
   * Reconcile credit ledger from any worklet message carrying
   * (lastProcessedPushSeq, bufferedSamples). Strictly guards finite numbers so
   * estimatedWorkletSamples can never become NaN.
   */
  reconcileWorkletReport({ lastProcessedPushSeq, bufferedSamples } = {}) {
    if (
      typeof lastProcessedPushSeq === "number" &&
      Number.isInteger(lastProcessedPushSeq) &&
      lastProcessedPushSeq >= 0
    ) {
      for (const [seq, samples] of this.inFlightPushes.entries()) {
        if (seq <= lastProcessedPushSeq) {
          this.inFlightPushes.delete(seq);
          this.inFlightSamples = Math.max(0, this.inFlightSamples - samples);
        }
      }
    }
    if (
      typeof bufferedSamples === "number" &&
      Number.isFinite(bufferedSamples) &&
      bufferedSamples >= 0
    ) {
      this.workletBufferedSamples = bufferedSamples;
    }
    return this.estimatedWorkletSamples;
  }

  fence({
    activeGenerationId = null,
    cancelledGenerationId = null,
    minAcceptedGenerationId = null,
  } = {}) {
    const nextMin = Math.max(
      this.minAcceptedGenerationId,
      activeGenerationId ?? 0,
      cancelledGenerationId != null ? cancelledGenerationId + 1 : 0,
      minAcceptedGenerationId ?? 0
    );
    const changed = nextMin > this.minAcceptedGenerationId;
    this.minAcceptedGenerationId = nextMin;
    const purgedItems = this._purgeBelow(nextMin);
    this._evictGenerationSets(nextMin);
    if (this.activeGenerationId < nextMin) {
      this.activeGenerationId = 0;
      this._clearCreditLedger();
    }
    return {
      changed,
      minAcceptedGenerationId: nextMin,
      purgedItems,
    };
  }

  isGenerationTruncated(generationId) {
    return this.overflowTruncatedGenerations.has(generationId);
  }

  clearGeneration(generationId) {
    this.overflowTruncatedGenerations.delete(generationId);
  }

  resetEpoch(connectionEpoch, initialGenerationId = 0) {
    this.connectionEpoch = Number.isInteger(connectionEpoch) ? connectionEpoch : this.connectionEpoch;
    this.minAcceptedGenerationId =
      typeof initialGenerationId === "number" && initialGenerationId >= 0 ? initialGenerationId : 0;
    this.activeGenerationId = 0;
    this.items = [];
    this.queuedChunks = 0;
    this.queuedBytes = 0;
    this.seqTracker.reset();
    this.nextPushSeq = 0;
    this._clearCreditLedger();
    this.overflowTruncatedGenerations.clear();
  }

  getDiagnostics() {
    return {
      connectionEpoch: this.connectionEpoch,
      minAcceptedGenerationId: this.minAcceptedGenerationId,
      activeGenerationId: this.activeGenerationId,
      queuedChunks: this.queuedChunks,
      queuedBytes: this.queuedBytes,
      inFlightPushCount: this.inFlightPushes.size,
      estimatedWorkletSamples: this.estimatedWorkletSamples,
      staleDroppedChunks: this.staleDroppedChunks,
      overflowDroppedChunks: this.overflowDroppedChunks,
      overflowDroppedBytes: this.overflowDroppedBytes,
      seqDroppedCount: this.seqTracker.droppedCount,
      seqOutOfOrderCount: this.seqTracker.outOfOrderCount,
    };
  }
}
