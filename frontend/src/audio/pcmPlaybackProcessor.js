/**
 * Self-contained, zero-import AudioWorklet processor for real-time PCM playback
 * (Decision D3). Exports PCMPlaybackEngine for deterministic Node Vitest testing.
 */

export class PCMPlaybackEngine {
  constructor(options = {}) {
    const sampleRate =
      typeof options.sampleRate === "number" && Number.isFinite(options.sampleRate) && options.sampleRate > 0
        ? options.sampleRate
        : 48000;
    const ringSeconds =
      typeof options.ringBufferSeconds === "number" &&
      Number.isFinite(options.ringBufferSeconds) &&
      options.ringBufferSeconds > 0
        ? options.ringBufferSeconds
        : 10;

    this.sampleRate = sampleRate;
    this.ringCapacity = Math.max(128, Math.round(sampleRate * ringSeconds));
    this.ring = new Float32Array(this.ringCapacity);
    this.postMessage = typeof options.postMessage === "function" ? options.postMessage : () => {};

    this.prebufferSamples = Math.max(1, Math.round(sampleRate * ((options.prebufferMs ?? 20) / 1000)));
    this.rampSamples = Math.max(1, Math.round(sampleRate * ((options.fadeOutMs ?? 5) / 1000)));
    this.progressIntervalSamples = Math.max(
      128,
      Math.round(sampleRate * ((options.progressIntervalMs ?? 100) / 1000))
    );
    this.throttleSamples = Math.max(
      128,
      Math.round(sampleRate * ((options.throttleMs ?? 250) / 1000))
    );

    this.state = "IDLE";
    this.connectionEpoch = 0;
    this.minAcceptedGenerationId = 0;
    this.activeGenerationId = 0;

    this.head = 0;
    this.tail = 0;
    this.bufferedSamples = 0;
    this.eosReceived = false;
    this.firstAudioPosted = false;
    this.currentGenRenderedSamples = 0;
    this.lastProcessedPushSeq = 0;

    this.lastOutputSample = 0;
    this.rampStartSample = 0;
    this.remainingRampSamples = 0;
    this.pendingFlushMeta = null;

    this.underrunCount = 0;
    this.totalDroppedSamples = 0;
    this.totalProcessedSamples = 0;
    this.lastProgressSample = 0;
    this.lastUnderrunEmitSample = -this.throttleSamples;
    this.lastOverflowEmitSample = -this.throttleSamples;
  }

  _clearRing() {
    this.head = 0;
    this.tail = 0;
    this.bufferedSamples = 0;
    this.eosReceived = false;
  }

  _emit(msg) {
    this.postMessage(msg);
  }

  _emitFlushed(meta, rampCompleted) {
    this._emit({
      type: "flushed",
      connectionEpoch: this.connectionEpoch,
      cancelledGenerationId: meta.cancelledGenerationId,
      minAcceptedGenerationId: meta.minAcceptedGenerationId,
      renderedSamples: meta.renderedSamples,
      bufferedSamples: this.bufferedSamples,
      rampCompleted,
      lastProcessedPushSeq: this.lastProcessedPushSeq,
    });
  }

  _writeSamples(samples) {
    const count = samples.length;
    const free = this.ringCapacity - this.bufferedSamples;
    const toWrite = count < free ? count : free;
    const dropped = count - toWrite;

    for (let i = 0; i < toWrite; i += 1) {
      const s = samples[i];
      this.ring[this.tail] = Number.isFinite(s) ? s : 0;
      this.tail += 1;
      if (this.tail === this.ringCapacity) this.tail = 0;
    }
    this.bufferedSamples += toWrite;
    return { accepted: toWrite, dropped };
  }

  handleMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    if (this.state === "SHUTDOWN") return;

    const { type } = msg;
    if (type === "reset") {
      this.connectionEpoch = Number.isInteger(msg.connectionEpoch) ? msg.connectionEpoch : this.connectionEpoch;
      this.minAcceptedGenerationId =
        typeof msg.initialGenerationId === "number" && msg.initialGenerationId >= 0
          ? msg.initialGenerationId
          : 0;
      this.activeGenerationId = 0;
      this._clearRing();
      this.firstAudioPosted = false;
      this.currentGenRenderedSamples = 0;
      this.lastProcessedPushSeq = 0;
      this.lastOutputSample = 0;
      this.rampStartSample = 0;
      this.remainingRampSamples = 0;
      this.pendingFlushMeta = null;
      this.underrunCount = 0;
      this.totalDroppedSamples = 0;
      this.lastProgressSample = this.totalProcessedSamples;
      this.lastUnderrunEmitSample = this.totalProcessedSamples - this.throttleSamples;
      this.lastOverflowEmitSample = this.totalProcessedSamples - this.throttleSamples;
      this.state = "IDLE";
      this._emit({
        type: "reset_ack",
        connectionEpoch: this.connectionEpoch,
        minAcceptedGenerationId: this.minAcceptedGenerationId,
      });
      return;
    }

    if (msg.connectionEpoch !== this.connectionEpoch) {
      return;
    }

    if (type === "config") {
      if (typeof msg.prebufferMs === "number" && Number.isFinite(msg.prebufferMs) && msg.prebufferMs >= 0) {
        this.prebufferSamples = Math.max(1, Math.round(this.sampleRate * (msg.prebufferMs / 1000)));
      }
      if (typeof msg.fadeOutMs === "number" && Number.isFinite(msg.fadeOutMs) && msg.fadeOutMs >= 0) {
        this.rampSamples = Math.max(1, Math.round(this.sampleRate * (msg.fadeOutMs / 1000)));
      }
      if (
        typeof msg.progressIntervalMs === "number" &&
        Number.isFinite(msg.progressIntervalMs) &&
        msg.progressIntervalMs > 0
      ) {
        this.progressIntervalSamples = Math.max(
          128,
          Math.round(this.sampleRate * (msg.progressIntervalMs / 1000))
        );
      }
      if (typeof msg.throttleMs === "number" && Number.isFinite(msg.throttleMs) && msg.throttleMs > 0) {
        this.throttleSamples = Math.max(128, Math.round(this.sampleRate * (msg.throttleMs / 1000)));
      }
      return;
    }

    if (type === "shutdown") {
      this._clearRing();
      this.pendingFlushMeta = null;
      this.lastOutputSample = 0;
      this.remainingRampSamples = 0;
      this.state = "SHUTDOWN";
      return;
    }

    if (type === "push") {
      const pushSeq =
        typeof msg.pushSeq === "number" && Number.isInteger(msg.pushSeq) && msg.pushSeq >= 0
          ? msg.pushSeq
          : this.lastProcessedPushSeq;
      if (pushSeq > this.lastProcessedPushSeq) {
        this.lastProcessedPushSeq = pushSeq;
      }

      const genId = typeof msg.generationId === "number" && Number.isInteger(msg.generationId) ? msg.generationId : 0;
      let samples = null;
      if (msg.samplesBuffer instanceof ArrayBuffer && msg.samplesBuffer.byteLength % 4 === 0) {
        samples = new Float32Array(msg.samplesBuffer);
      } else if (msg.samples instanceof Float32Array) {
        samples = msg.samples;
      } else {
        this._emit({
          type: "push_ack",
          connectionEpoch: this.connectionEpoch,
          pushSeq,
          generationId: genId,
          acceptedSamples: 0,
          droppedSamples: 0,
          bufferedSamples: this.bufferedSamples,
          lastProcessedPushSeq: this.lastProcessedPushSeq,
          rejectedReason: "invalid_samples",
        });
        return;
      }

      if (genId < 1 || genId < this.minAcceptedGenerationId) {
        this._emit({
          type: "push_ack",
          connectionEpoch: this.connectionEpoch,
          pushSeq,
          generationId: genId,
          acceptedSamples: 0,
          droppedSamples: samples.length,
          bufferedSamples: this.bufferedSamples,
          lastProcessedPushSeq: this.lastProcessedPushSeq,
          rejectedReason: "stale_generation",
        });
        return;
      }

      if (genId > this.activeGenerationId) {
        // Implicit forward advance (or first chunk of Turn N+1 arriving during RAMPING_DOWN).
        this._clearRing();
        this.activeGenerationId = genId;
        this.firstAudioPosted = false;
        this.currentGenRenderedSamples = 0;
        this.underrunCount = 0;
        if (this.state === "IDLE") {
          this.state = "BUFFERING";
        }
      } else if (genId < this.activeGenerationId) {
        this._emit({
          type: "push_ack",
          connectionEpoch: this.connectionEpoch,
          pushSeq,
          generationId: genId,
          acceptedSamples: 0,
          droppedSamples: samples.length,
          bufferedSamples: this.bufferedSamples,
          lastProcessedPushSeq: this.lastProcessedPushSeq,
          rejectedReason: "stale_generation",
        });
        return;
      } else if (this.state === "IDLE") {
        this.state = "BUFFERING";
      }

      const { accepted, dropped } = this._writeSamples(samples);
      if (dropped > 0) {
        this.totalDroppedSamples += dropped;
        if (this.totalProcessedSamples - this.lastOverflowEmitSample >= this.throttleSamples) {
          this.lastOverflowEmitSample = this.totalProcessedSamples;
          this._emit({
            type: "overflow",
            connectionEpoch: this.connectionEpoch,
            generationId: genId,
            droppedSamples: dropped,
            totalDroppedSamples: this.totalDroppedSamples,
          });
        }
      }

      const ack = {
        type: "push_ack",
        connectionEpoch: this.connectionEpoch,
        pushSeq,
        generationId: genId,
        acceptedSamples: accepted,
        droppedSamples: dropped,
        bufferedSamples: this.bufferedSamples,
        lastProcessedPushSeq: this.lastProcessedPushSeq,
      };
      if (dropped > 0) {
        ack.rejectedReason = "overflow";
      }
      this._emit(ack);
      return;
    }

    if (type === "eos") {
      const genId = typeof msg.generationId === "number" && Number.isInteger(msg.generationId) ? msg.generationId : 0;
      if (genId < 1 || genId < this.minAcceptedGenerationId) return;
      if (
        (this.state === "IDLE" || this.state === "RAMPING_DOWN") &&
        this.bufferedSamples === 0 &&
        this.currentGenRenderedSamples === 0
      ) {
        this._emit({
          type: "eos_noop",
          connectionEpoch: this.connectionEpoch,
          generationId: genId,
          bufferedSamples: this.bufferedSamples,
          lastProcessedPushSeq: this.lastProcessedPushSeq,
        });
        return;
      }
      if (genId === this.activeGenerationId) {
        this.eosReceived = true;
      }
      return;
    }

    if (type === "flush") {
      const nextMin =
        typeof msg.minAcceptedGenerationId === "number" && Number.isInteger(msg.minAcceptedGenerationId)
          ? msg.minAcceptedGenerationId
          : this.minAcceptedGenerationId;
      const cancelledGenerationId =
        typeof msg.cancelledGenerationId === "number" && Number.isInteger(msg.cancelledGenerationId)
          ? msg.cancelledGenerationId
          : 0;

      const fenceAdvanced = nextMin > this.minAcceptedGenerationId;
      const hasActiveStale = this.activeGenerationId > 0 && this.activeGenerationId < nextMin;
      if (fenceAdvanced) {
        this.minAcceptedGenerationId = nextMin;
      }

      // Silent fence-only update (M26-FA-M4 / M32-CONC-04): advance fence without disturbing active playback or emitting flushed.
      if (msg.fenceOnly === true) {
        if (this.activeGenerationId > 0 && this.activeGenerationId < this.minAcceptedGenerationId) {
          this._clearRing();
          this.activeGenerationId = 0;
          this.firstAudioPosted = false;
          this.currentGenRenderedSamples = 0;
          this.eosReceived = false;
          if (this.state !== "RAMPING_DOWN") {
            this.lastOutputSample = 0;
            this.pendingFlushMeta = null;
            this.rampStartSample = 0;
            this.remainingRampSamples = 0;
            this.state = "IDLE";
          }
        }
        return;
      }

      const hasValidActive =
        this.activeGenerationId > 0 && this.activeGenerationId >= this.minAcceptedGenerationId;

      // Case A: Newer valid generation is already active while not ramping down; advance fence only.
      if (this.state !== "RAMPING_DOWN" && hasValidActive) {
        return;
      }

      if (msg.immediate === true) {
        // M26-FA-L4: avoid duplicate flushed/playback_stopped when already IDLE after ramp finished.
        if (
          !fenceAdvanced &&
          !hasActiveStale &&
          this.state === "IDLE" &&
          this.pendingFlushMeta === null
        ) {
          return;
        }
        // Synchronously purge ring samples belonging to < minAcceptedGenerationId.
        if (this.activeGenerationId < this.minAcceptedGenerationId) {
          this._clearRing();
          this.activeGenerationId = 0;
          this.firstAudioPosted = false;
        }
        const flushedRenderedSamples = hasValidActive ? 0 : this.currentGenRenderedSamples;
        if (!hasValidActive) {
          this.currentGenRenderedSamples = 0;
        }
        const flushMeta = {
          cancelledGenerationId,
          minAcceptedGenerationId: this.minAcceptedGenerationId,
          renderedSamples: flushedRenderedSamples,
        };
        // Case B: Preserve pendingFlushMeta.renderedSamples when suspended mid-ramp for same cancelled gen.
        if (this.pendingFlushMeta && this.pendingFlushMeta.cancelledGenerationId === cancelledGenerationId) {
          flushMeta.renderedSamples = this.pendingFlushMeta.renderedSamples + flushedRenderedSamples;
        } else if (this.pendingFlushMeta) {
          this._emitFlushed(this.pendingFlushMeta, false);
        }
        this.pendingFlushMeta = null;
        this.rampStartSample = 0;
        this.remainingRampSamples = 0;
        this.lastOutputSample = 0;
        // Preserve already-buffered Turn N+1 across suspended immediate flush (M26-AUD-M4).
        if (hasValidActive && this.bufferedSamples > 0) {
          this.state =
            this.bufferedSamples >= this.prebufferSamples || this.eosReceived
              ? "PLAYING"
              : "BUFFERING";
        } else {
          this.state = "IDLE";
        }
        this._emitFlushed(flushMeta, true);
        return;
      }

      // Case C: Already ramping down.
      if (this.state === "RAMPING_DOWN") {
        // Guarantee #8: duplicate/stale flushes must be strict no-ops (M26-AUD-H2).
        if (
          !hasActiveStale &&
          this.pendingFlushMeta !== null &&
          this.pendingFlushMeta.cancelledGenerationId === cancelledGenerationId
        ) {
          return;
        }
        // Late flush strictly below buffered Turn N+1 while ramping down must not clobber it.
        if (!hasActiveStale && hasValidActive) {
          return;
        }
        if (this.activeGenerationId < this.minAcceptedGenerationId) {
          this._clearRing();
          this.activeGenerationId = 0;
          this.firstAudioPosted = false;
        }
        const flushedRenderedSamples = hasValidActive ? 0 : this.currentGenRenderedSamples;
        if (!hasValidActive) {
          this.currentGenRenderedSamples = 0;
        }
        const flushMeta = {
          cancelledGenerationId,
          minAcceptedGenerationId: this.minAcceptedGenerationId,
          renderedSamples: flushedRenderedSamples,
        };
        const currentRampSample = this.rampStartSample * (this.remainingRampSamples / this.rampSamples);
        if (this.pendingFlushMeta && this.pendingFlushMeta.cancelledGenerationId !== cancelledGenerationId) {
          this._emitFlushed(this.pendingFlushMeta, false);
        }
        if (Math.abs(currentRampSample) > 1e-6) {
          this.rampStartSample = currentRampSample;
          this.remainingRampSamples = this.rampSamples;
          this.pendingFlushMeta = flushMeta;
        } else {
          this.pendingFlushMeta = null;
          this.rampStartSample = 0;
          this.remainingRampSamples = 0;
          this.lastOutputSample = 0;
          this.state = "IDLE";
          this._emitFlushed(flushMeta, true);
        }
        return;
      }

      // Case D: Not ramping down and no valid active generation.
      if (!fenceAdvanced && !hasActiveStale && this.state === "IDLE") {
        return;
      }

      // Synchronously purge ring samples belonging to < minAcceptedGenerationId.
      if (this.activeGenerationId < this.minAcceptedGenerationId) {
        this._clearRing();
        this.activeGenerationId = 0;
        this.firstAudioPosted = false;
      }

      const flushedRenderedSamples = this.currentGenRenderedSamples;
      this.currentGenRenderedSamples = 0;
      const flushMeta = {
        cancelledGenerationId,
        minAcceptedGenerationId: this.minAcceptedGenerationId,
        renderedSamples: flushedRenderedSamples,
      };

      if (this.state !== "PLAYING" || Math.abs(this.lastOutputSample) <= 1e-6) {
        this.pendingFlushMeta = null;
        this.rampStartSample = 0;
        this.remainingRampSamples = 0;
        this.lastOutputSample = 0;
        this.state = "IDLE";
        this._emitFlushed(flushMeta, true);
        return;
      }

      this.rampStartSample = this.lastOutputSample;
      this.remainingRampSamples = this.rampSamples;
      this.pendingFlushMeta = flushMeta;
      this.state = "RAMPING_DOWN";
    }
  }

  process(outputs, currentTime = 0) {
    if (this.state === "SHUTDOWN") {
      return false;
    }

    const outputChannels = outputs && outputs[0];
    if (!outputChannels || outputChannels.length === 0) {
      return true;
    }

    const ch0 = outputChannels[0];
    const numChannels = outputChannels.length;
    const frames = ch0.length;
    let sawUnderrun = false;

    for (let i = 0; i < frames; i += 1) {
      let sample = 0;

      if (this.state === "RAMPING_DOWN") {
        sample = this.rampStartSample * (this.remainingRampSamples / this.rampSamples);
        this.remainingRampSamples -= 1;
        this.lastOutputSample = sample;

        if (this.remainingRampSamples <= 0) {
          const completedMeta = this.pendingFlushMeta || {
            cancelledGenerationId: 0,
            minAcceptedGenerationId: this.minAcceptedGenerationId,
            renderedSamples: 0,
          };
          this.pendingFlushMeta = null;
          this.rampStartSample = 0;
          this.remainingRampSamples = 0;
          this.lastOutputSample = 0;

          if (this.bufferedSamples > 0) {
            this.state =
              this.bufferedSamples >= this.prebufferSamples || this.eosReceived
                ? "PLAYING"
                : "BUFFERING";
          } else {
            this.state = "IDLE";
          }
          this._emitFlushed(completedMeta, true);
        }
      } else if (this.state === "BUFFERING") {
        if (this.bufferedSamples >= this.prebufferSamples || (this.eosReceived && this.bufferedSamples > 0)) {
          this.state = "PLAYING";
        } else if (this.eosReceived && this.bufferedSamples === 0) {
          const genId = this.activeGenerationId;
          this.eosReceived = false;
          this.state = "IDLE";
          this._emit({
            type: "eos_noop",
            connectionEpoch: this.connectionEpoch,
            generationId: genId,
            bufferedSamples: 0,
            lastProcessedPushSeq: this.lastProcessedPushSeq,
          });
        }
      }

      if (this.state === "PLAYING") {
        if (this.bufferedSamples > 0) {
          sample = this.ring[this.head];
          this.head += 1;
          if (this.head === this.ringCapacity) this.head = 0;
          this.bufferedSamples -= 1;
          this.lastOutputSample = sample;

          if (!this.firstAudioPosted) {
            this.firstAudioPosted = true;
            this._emit({
              type: "first_audio_played",
              connectionEpoch: this.connectionEpoch,
              generationId: this.activeGenerationId,
              renderedSamples: 0,
              contextTime: currentTime,
              bufferedSamples: this.bufferedSamples,
              lastProcessedPushSeq: this.lastProcessedPushSeq,
            });
          }
          this.currentGenRenderedSamples += 1;

          if (this.eosReceived && this.bufferedSamples === 0) {
            const drainedGen = this.activeGenerationId;
            const rendered = this.currentGenRenderedSamples;
            this.eosReceived = false;
            this.activeGenerationId = 0;
            this.firstAudioPosted = false;
            this.currentGenRenderedSamples = 0;
            this.lastOutputSample = 0;
            this.state = "IDLE";
            this._emit({
              type: "drained",
              connectionEpoch: this.connectionEpoch,
              generationId: drainedGen,
              renderedSamples: rendered,
              bufferedSamples: 0,
              lastProcessedPushSeq: this.lastProcessedPushSeq,
            });
          }
        } else if (this.eosReceived) {
          const drainedGen = this.activeGenerationId;
          const rendered = this.currentGenRenderedSamples;
          this.eosReceived = false;
          this.activeGenerationId = 0;
          this.firstAudioPosted = false;
          this.currentGenRenderedSamples = 0;
          this.lastOutputSample = 0;
          this.state = "IDLE";
          this._emit({
            type: "drained",
            connectionEpoch: this.connectionEpoch,
            generationId: drainedGen,
            renderedSamples: rendered,
            bufferedSamples: 0,
            lastProcessedPushSeq: this.lastProcessedPushSeq,
          });
        } else {
          sample = 0;
          this.lastOutputSample = 0;
          sawUnderrun = true;
        }
      }

      ch0[i] = sample;
      for (let ch = 1; ch < numChannels; ch += 1) {
        outputChannels[ch][i] = sample;
      }
    }

    this.totalProcessedSamples += frames;

    if (sawUnderrun) {
      this.underrunCount += 1;
      if (this.totalProcessedSamples - this.lastUnderrunEmitSample >= this.throttleSamples) {
        this.lastUnderrunEmitSample = this.totalProcessedSamples;
        this._emit({
          type: "underrun",
          connectionEpoch: this.connectionEpoch,
          generationId: this.activeGenerationId,
          underrunCount: this.underrunCount,
          bufferedSamples: this.bufferedSamples,
        });
      }
    }

    if (
      (this.state === "PLAYING" || this.state === "BUFFERING" || this.state === "RAMPING_DOWN") &&
      this.totalProcessedSamples - this.lastProgressSample >= this.progressIntervalSamples
    ) {
      this.lastProgressSample = this.totalProcessedSamples;
      this._emit({
        type: "progress",
        connectionEpoch: this.connectionEpoch,
        generationId: this.activeGenerationId,
        renderedSamples: this.currentGenRenderedSamples,
        bufferedSamples: this.bufferedSamples,
        totalDroppedSamples: this.totalDroppedSamples,
        lastProcessedPushSeq: this.lastProcessedPushSeq,
      });
    }

    return true;
  }
}

if (typeof AudioWorkletProcessor !== "undefined" && typeof registerProcessor === "function") {
  class PCMPlaybackWorkletProcessor extends AudioWorkletProcessor {
    constructor(options) {
      super();
      const processorOptions = (options && options.processorOptions) || {};
      this.engine = new PCMPlaybackEngine({
        sampleRate: typeof sampleRate === "number" ? sampleRate : 48000,
        ringBufferSeconds: processorOptions.ringBufferSeconds ?? 10,
        prebufferMs: processorOptions.prebufferMs ?? 20,
        fadeOutMs: processorOptions.fadeOutMs ?? 5,
        progressIntervalMs: processorOptions.progressIntervalMs ?? 100,
        throttleMs: processorOptions.throttleMs ?? 250,
        postMessage: (msg) => this.port.postMessage(msg),
      });
      this.port.onmessage = (event) => this.engine.handleMessage(event.data);
    }

    process(_inputs, outputs) {
      return this.engine.process(outputs, typeof currentTime === "number" ? currentTime : 0);
    }
  }

  registerProcessor("pcm-playback-processor", PCMPlaybackWorkletProcessor);
}
