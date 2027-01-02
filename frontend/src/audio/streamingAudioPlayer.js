/**
 * Browser streaming audio player managing AudioContext user-gesture unlock,
 * per-module AudioWorklet caching, PCM playback + capture pipelines,
 * bounded 2 MiB MP3 fallback decoding, REST OTP audio coordination,
 * processorerror single-retry recovery, and deterministic disposal.
 */

import {
  CODEC_MP3,
  FLAG_EOS,
  codecToSampleRate,
} from "../streaming/protocol.js";
import {
  LinearResampler,
  decodePcm16LeToFloat32,
  toTransferableBuffer,
} from "./pcmCodec.js";
import { AudioPlaybackQueue } from "./playbackQueue.js";

export const MAX_MP3_BYTES = 2 * 1024 * 1024; // 2 MiB (Decision D5)
export const MAX_PROCESSOR_RETRIES = 1;

// Per-AudioContext, per-module addModule cache with error eviction (§12).
const moduleLoadCache = new WeakMap();

export function loadWorkletModuleCached(audioContext, moduleUrl) {
  let perContext = moduleLoadCache.get(audioContext);
  if (!perContext) {
    perContext = new Map();
    moduleLoadCache.set(audioContext, perContext);
  }
  const existing = perContext.get(moduleUrl);
  if (existing) return existing;

  const promise = Promise.resolve()
    .then(() => audioContext.audioWorklet.addModule(moduleUrl))
    .catch((err) => {
      perContext.delete(moduleUrl);
      throw err;
    });
  perContext.set(moduleUrl, promise);
  return promise;
}

function concatUint8Arrays(chunks, totalBytes) {
  const merged = new Uint8Array(totalBytes);
  let offset = 0;
  for (let i = 0; i < chunks.length; i += 1) {
    merged.set(chunks[i], offset);
    offset += chunks[i].byteLength;
  }
  return merged;
}

function base64ToArrayBuffer(base64) {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes.buffer;
}

export class StreamingAudioPlayer {
  constructor(options = {}) {
    this.AudioContextCtor =
      options.AudioContextCtor ??
      (typeof globalThis.window !== "undefined"
        ? globalThis.window.AudioContext || globalThis.window.webkitAudioContext
        : null);
    this.AudioWorkletNodeCtor =
      options.AudioWorkletNodeCtor ??
      (typeof globalThis.AudioWorkletNode !== "undefined" ? globalThis.AudioWorkletNode : null);
    this.mediaDevices =
      options.mediaDevices !== undefined
        ? options.mediaDevices
        : typeof globalThis.navigator !== "undefined"
          ? globalThis.navigator.mediaDevices
          : null;

    // Static new URL(..., import.meta.url) expressions for Vite 5 worklet bundling (D3).
    this.playbackWorkletUrl =
      options.playbackWorkletUrl ?? new URL("./pcmPlaybackProcessor.js", import.meta.url).href;
    this.captureWorkletUrl =
      options.captureWorkletUrl ?? new URL("./pcmCaptureProcessor.js", import.meta.url).href;

    this.setTimeoutFn = options.setTimeoutFn ?? ((fn, ms) => globalThis.setTimeout(fn, ms));
    this.clearTimeoutFn = options.clearTimeoutFn ?? ((id) => globalThis.clearTimeout(id));
    this.maxMp3Bytes = options.maxMp3Bytes ?? MAX_MP3_BYTES;
    this.queue = options.queue ?? new AudioPlaybackQueue(options.queueOptions);
    this.resampler = new LinearResampler(24000, 48000);

    // Callbacks
    this.onFirstAudioPlayed = options.onFirstAudioPlayed ?? (() => {});
    this.onPlaybackProgress = options.onPlaybackProgress ?? (() => {});
    this.onPlaybackFlushed = options.onPlaybackFlushed ?? (() => {});
    this.onPlaybackDrained = options.onPlaybackDrained ?? (() => {});
    this.onEosNoop = options.onEosNoop ?? (() => {});
    this.onUnderrun = options.onUnderrun ?? (() => {});
    this.onOverflow = options.onOverflow ?? (() => {});
    this.onAudioStateChange = options.onAudioStateChange ?? (() => {});
    this.onCaptureFrame = options.onCaptureFrame ?? (() => {});
    this.onCaptureLevel = options.onCaptureLevel ?? (() => {});
    this.onCaptureEnded = options.onCaptureEnded ?? (() => {});
    this.onAudioError = options.onAudioError ?? (() => {});
    this.onTruncation = options.onTruncation ?? (() => {});
    this.onMp3Finished = options.onMp3Finished ?? (() => {});

    this.audioContext = null;
    this.gainNode = null;
    this.analyserNode = null;
    this.analyserData = null;
    this.playbackNode = null;
    this.playbackInitPromise = null;

    this.mediaStream = null;
    this.mediaStreamSource = null;
    this.captureNode = null;
    this.mutedSink = null;
    this.captureInitPromise = null;
    this.captureEnabled = false;

    this.connectionEpoch = 0;
    this.disposed = false;
    this.processorRetryCount = 0;
    this.pendingRampFlush = false;
    this.pendingRampCancelledGenId = 0;
    this.lastActiveWsGenerationId = 0;
    this.nonOtpInterruptSeq = 0;
    this.captureStartEpoch = 0;
    this.nextCaptureFlushSeq = 0;
    this.flushAckWaiters = new Map();

    this.eosSentForGen = new Set();
    this.renderedSamplesByGen = new Map();
    this.mp3BufferByGen = new Map();
    this.mp3HandledGens = new Set();
    this.mp3OverflowWarned = new Set();
    this.activeBufferSource = null;
    this.activeBufferSourceGen = 0;
    this.activeBufferSourceIsRestOtp = false;

    this.underrunCount = 0;
    this.totalDroppedSamples = 0;
    this.playbackState = "idle";
  }

  get isSuspended() {
    return Boolean(this.audioContext && this.audioContext.state === "suspended");
  }

  get isPlaybackReady() {
    return Boolean(this.playbackNode && !this.disposed);
  }

  get hasActiveBufferSource() {
    return Boolean(this.activeBufferSource);
  }

  get isRestOtpPlaying() {
    return Boolean(this.activeBufferSource && this.activeBufferSourceIsRestOtp);
  }

  stopActiveBufferSource() {
    if (!this.activeBufferSource) return false;
    this.nonOtpInterruptSeq += 1;
    this._stopActiveBufferSource();
    if (this.queue.activeGenerationId === 0) {
      this.playbackState = "idle";
    }
    return true;
  }

  hasActiveMp3ForGen(generationId) {
    return (
      this.mp3BufferByGen.has(generationId) ||
      this.mp3HandledGens.has(generationId) ||
      this.activeBufferSourceGen === generationId
    );
  }

  resetForNewCall() {
    this.disposed = false;
    this.processorRetryCount = 0;
    this.pendingRampFlush = false;
    this.pendingRampCancelledGenId = 0;
    this.lastActiveWsGenerationId = 0;
    this.nonOtpInterruptSeq = 0;
    this.captureStartEpoch = 0;
    this.nextCaptureFlushSeq = 0;
    this.activeBufferSourceIsRestOtp = false;
    this._resolveFlushWaiters();
    this.underrunCount = 0;
    this.totalDroppedSamples = 0;
    this.playbackState = "idle";
    this.eosSentForGen.clear();
    this.renderedSamplesByGen.clear();
    this.mp3BufferByGen.clear();
    this.mp3HandledGens.clear();
    this.mp3OverflowWarned.clear();
  }

  _resolveFlushWaiters(flushSeq = null) {
    if (this.flushAckWaiters.size === 0) return;
    if (flushSeq === null) {
      const entries = Array.from(this.flushAckWaiters.values());
      this.flushAckWaiters.clear();
      for (const done of entries) {
        done(false);
      }
      return;
    }
    for (const [seq, done] of Array.from(this.flushAckWaiters.entries())) {
      if (seq <= flushSeq) {
        this.flushAckWaiters.delete(seq);
        done(true);
      }
    }
  }

  /**
   * Must be invoked synchronously inside the Start Call click handler BEFORE any await
   * to preserve Safari/iOS WebKit transient user activation (§12).
   */
  unlockOnUserGesture() {
    if (this.disposed) return null;
    if (
      typeof globalThis.window !== "undefined" &&
      globalThis.window.isSecureContext === false
    ) {
      this.onAudioError({
        code: "insecure_context",
        message: "Streaming microphone and audio require HTTPS or localhost.",
      });
      return null;
    }
    if (!this.AudioContextCtor) {
      this.onAudioError({ code: "audio_unsupported", message: "Web Audio API unavailable." });
      return null;
    }

    if (!this.audioContext) {
      const ctx = new this.AudioContextCtor();
      this.audioContext = ctx;
      this.queue.setOutputSampleRate(ctx.sampleRate || 48000);
      this.resampler.setRates(24000, ctx.sampleRate || 48000);

      ctx.onstatechange = () => {
        if (this.disposed || this.audioContext !== ctx) return;
        const state = ctx.state;
        this.onAudioStateChange(state);
        if (state === "suspended" && this.pendingRampFlush && this.playbackNode) {
          const cancelledGen = this.pendingRampCancelledGenId;
          this.pendingRampFlush = false;
          this.pendingRampCancelledGenId = 0;
          try {
            this.playbackNode.port.postMessage({
              type: "flush",
              connectionEpoch: this.connectionEpoch,
              minAcceptedGenerationId: this.queue.minAcceptedGenerationId,
              cancelledGenerationId: cancelledGen,
              reason: "context_suspended",
              immediate: true,
            });
          } catch {
            /* port may already be closed */
          }
        }
      };
    }

    if (this.audioContext.state === "suspended") {
      Promise.resolve(this.audioContext.resume()).catch(() => {});
    }
    this.onAudioStateChange(this.audioContext.state);
    return this.audioContext;
  }

  resumeContext() {
    if (!this.audioContext || this.disposed) return Promise.resolve(false);
    return Promise.resolve(this.audioContext.resume())
      .then(() => {
        if (!this.disposed && this.audioContext) {
          this.onAudioStateChange(this.audioContext.state);
          return this.audioContext.state === "running";
        }
        return false;
      })
      .catch(() => false);
  }

  async initPlayback() {
    if (this.disposed) return false;
    if (this.playbackNode) return true;
    if (this.playbackInitPromise) return this.playbackInitPromise;

    const ctx = this.audioContext || this.unlockOnUserGesture();
    if (!ctx) return false;
    if (!ctx.audioWorklet || !this.AudioWorkletNodeCtor) {
      this.onAudioError({
        code: "worklet_unsupported",
        message: "AudioWorklet is not supported in this browser; text responses remain available.",
      });
      return false;
    }

    const initEpoch = this.connectionEpoch;
    const initPromise = (async () => {
      try {
        await loadWorkletModuleCached(ctx, this.playbackWorkletUrl);
      } catch (err) {
        if (!this.disposed && this.audioContext === ctx) {
          this.onAudioError({
            code: "worklet_load_failed",
            message: `Could not load playback audio module: ${err?.message || "unknown error"}`,
          });
        }
        return false;
      }

      // Pre-init cancellation / disposal guard (§10.3).
      if (this.disposed || this.audioContext !== ctx) {
        return false;
      }

      let node;
      try {
        node = new this.AudioWorkletNodeCtor(ctx, "pcm-playback-processor", {
          numberOfInputs: 0,
          numberOfOutputs: 1,
          outputChannelCount: [2],
          processorOptions: {
            ringBufferSeconds: 10,
            prebufferMs: 20,
            fadeOutMs: 5,
            progressIntervalMs: 100,
            throttleMs: 250,
          },
        });
      } catch (err) {
        if (!this.disposed && this.audioContext === ctx) {
          this.onAudioError({
            code: "worklet_load_failed",
            message: `Could not initialize playback audio node: ${err?.message || "unknown error"}`,
          });
        }
        return false;
      }

      const gain = ctx.createGain();
      gain.gain.value = 1;
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 64;

      node.connect(gain);
      gain.connect(analyser);
      analyser.connect(ctx.destination);

      node.onprocessorerror = () => {
        if (this.disposed || this.playbackNode !== node) return;
        this._handleProcessorError();
      };
      node.port.onmessage = (event) => {
        if (this.disposed || this.playbackNode !== node) return;
        this._handlePlaybackMessage(event.data);
      };

      this.playbackNode = node;
      this.gainNode = gain;
      this.analyserNode = analyser;
      this.analyserData = new Uint8Array(analyser.frequencyBinCount || 32);

      // Replay latest config + reset with latest epoch and fence (§10.3).
      this._postPlaybackConfig();
      node.port.postMessage({
        type: "reset",
        connectionEpoch: this.connectionEpoch,
        initialGenerationId: this.queue.minAcceptedGenerationId,
      });

      if (initEpoch !== this.connectionEpoch) {
        this.queue.reconcileWorkletReport({ lastProcessedPushSeq: 0, bufferedSamples: 0 });
      }
      this._pumpQueue();
      return true;
    })().finally(() => {
      if (this.playbackInitPromise === initPromise) {
        this.playbackInitPromise = null;
      }
    });

    this.playbackInitPromise = initPromise;
    return initPromise;
  }

  _postPlaybackConfig() {
    if (!this.playbackNode) return;
    this.playbackNode.port.postMessage({
      type: "config",
      connectionEpoch: this.connectionEpoch,
      prebufferMs: 20,
      fadeOutMs: 5,
      progressIntervalMs: 100,
      throttleMs: 250,
    });
  }

  _teardownPlaybackNode() {
    const node = this.playbackNode;
    this.playbackNode = null;
    this.pendingRampFlush = false;
    this.pendingRampCancelledGenId = 0;
    if (node) {
      try {
        node.onprocessorerror = null;
        node.port.onmessage = null;
        node.port.postMessage({ type: "shutdown", connectionEpoch: this.connectionEpoch });
        node.port.close?.();
      } catch {
        /* ignore teardown errors */
      }
      try {
        node.disconnect();
      } catch {
        /* ignore */
      }
    }
    try {
      this.gainNode?.disconnect();
      this.analyserNode?.disconnect();
    } catch {
      /* ignore */
    }
    this.gainNode = null;
    this.analyserNode = null;
    this.analyserData = null;
  }

  _handleProcessorError() {
    this._teardownPlaybackNode();
    this.resampler.reset();
    this.queue.reconcileWorkletReport({ lastProcessedPushSeq: 0, bufferedSamples: 0 });
    this.queue.inFlightPushes.clear();
    this.queue.inFlightSamples = 0;
    this.playbackState = "idle";

    if (this.processorRetryCount < MAX_PROCESSOR_RETRIES && !this.disposed) {
      this.processorRetryCount += 1;
      this.initPlayback().catch(() => {});
      return;
    }

    this.onAudioError({
      code: "processor_error",
      message: "Audio playback engine encountered an error; continuing with text responses.",
    });
  }

  _handlePlaybackMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    if (msg.connectionEpoch !== this.connectionEpoch) return;

    this.queue.reconcileWorkletReport({
      lastProcessedPushSeq: msg.lastProcessedPushSeq,
      bufferedSamples: msg.bufferedSamples,
    });

    switch (msg.type) {
      case "first_audio_played":
        this.playbackState = "playing";
        this.lastActiveWsGenerationId = Math.max(
          this.lastActiveWsGenerationId,
          msg.generationId || 0
        );
        this.onFirstAudioPlayed(msg);
        break;
      case "progress":
        this.renderedSamplesByGen.set(msg.generationId, msg.renderedSamples || 0);
        this.onPlaybackProgress(msg);
        break;
      case "push_ack":
        break;
      case "underrun":
        this.underrunCount = msg.underrunCount ?? this.underrunCount + 1;
        this.onUnderrun(msg);
        break;
      case "overflow":
        this.totalDroppedSamples = msg.totalDroppedSamples ?? this.totalDroppedSamples;
        this.onOverflow(msg);
        break;
      case "flushed":
        if (msg.rampCompleted) {
          this.pendingRampFlush = false;
          this.pendingRampCancelledGenId = 0;
        }
        if (
          !this.activeBufferSource &&
          (this.queue.activeGenerationId === 0 ||
            this.queue.activeGenerationId < this.queue.minAcceptedGenerationId)
        ) {
          this.playbackState = "idle";
        }
        this.onPlaybackFlushed(msg);
        break;
      case "drained":
        this.pendingRampFlush = false;
        this.pendingRampCancelledGenId = 0;
        this.renderedSamplesByGen.set(msg.generationId, msg.renderedSamples || 0);
        this.playbackState = "idle";
        this.onPlaybackDrained(msg);
        // Prune completed generation entries and reset resampler for next turn onset (L1/L4).
        this.eosSentForGen.delete(msg.generationId);
        this.renderedSamplesByGen.delete(msg.generationId);
        this.mp3HandledGens.delete(msg.generationId);
        this.mp3OverflowWarned.delete(msg.generationId);
        this.queue.clearGeneration(msg.generationId);
        this.resampler.reset();
        break;
      case "eos_noop":
        this.playbackState = "idle";
        this.onEosNoop(msg);
        break;
      case "reset_ack":
        this.pendingRampFlush = false;
        this.pendingRampCancelledGenId = 0;
        this.playbackState = "idle";
        break;
      case "error":
        this.onAudioError({ code: msg.code || "worklet_error", message: msg.message || "Audio error" });
        break;
      default:
        break;
    }

    this._pumpQueue();
  }

  _pumpQueue() {
    if (!this.playbackNode || this.disposed) return;
    const dstRate = this.audioContext?.sampleRate || 48000;

    while (this.queue.canDispatchNext()) {
      const item = this.queue.dequeue();
      if (!item) break;

      if (item.kind === "eos") {
        if (!this.eosSentForGen.has(item.generationId)) {
          this.eosSentForGen.add(item.generationId);
          this.playbackNode.port.postMessage({
            type: "eos",
            connectionEpoch: this.connectionEpoch,
            generationId: item.generationId,
          });
        }
        continue;
      }

      if (item.generationId < this.queue.minAcceptedGenerationId) {
        continue;
      }

      // Authoritative sample rate comes strictly from binary frame header codec (§6).
      this.resampler.setRates(item.sampleRate, dstRate);
      const floatSamples = decodePcm16LeToFloat32(item.payload);
      const resampled = this.resampler.process(floatSamples);
      if (resampled.length === 0) continue;

      const pushSeq = this.queue.recordPush(resampled.length);
      const samplesBuffer = toTransferableBuffer(resampled);
      this.playbackNode.port.postMessage(
        {
          type: "push",
          connectionEpoch: this.connectionEpoch,
          pushSeq,
          generationId: item.generationId,
          samplesBuffer,
        },
        [samplesBuffer]
      );
    }
  }

  handleBinaryFrame(frame) {
    if (this.disposed || !frame) return { accepted: false, reason: "disposed" };

    if (frame.codec === CODEC_MP3) {
      return this._handleMp3Frame(frame);
    }

    const rate = codecToSampleRate(frame.codec);
    if (rate === null) return { accepted: false, reason: "invalid_codec" };

    const result = this.queue.enqueue(frame);
    if (result.implicitAdvanceFrom != null) {
      // Cross-codec implicit advance: bump fence and clear older MP3/PCM state (M26-AUD-M3).
      this.queue.fence({ minAcceptedGenerationId: frame.generationId });
      this._evictPerGenMaps(frame.generationId);
      this.resampler.reset(rate, this.audioContext?.sampleRate || 48000);
      this._stopActiveBufferSource();
      if (this.playbackNode) {
        const immediate = !this.audioContext || this.audioContext.state !== "running";
        this.pendingRampFlush = !immediate;
        this.pendingRampCancelledGenId = immediate ? 0 : result.implicitAdvanceFrom;
        this.playbackNode.port.postMessage({
          type: "flush",
          connectionEpoch: this.connectionEpoch,
          minAcceptedGenerationId: frame.generationId,
          cancelledGenerationId: result.implicitAdvanceFrom,
          reason: "implicit_advance",
          immediate,
        });
      }
    }

    if (result.overflowed) {
      this.onTruncation({ generationId: frame.generationId, kind: "pcm_queue_overflow" });
    }

    if (result.accepted && frame.payload?.byteLength > 0) {
      // M26-FA-M2: stop active REST OTP or older-generation AudioBufferSourceNode before newer WS PCM plays.
      if (
        this.activeBufferSource !== null &&
        (this.activeBufferSourceIsRestOtp || this.activeBufferSourceGen < frame.generationId)
      ) {
        this._stopActiveBufferSource();
      }
      this.lastActiveWsGenerationId = Math.max(this.lastActiveWsGenerationId, frame.generationId);
    }

    this._pumpQueue();
    return result;
  }

  enqueueFallbackEos(generationId) {
    if (this.disposed) return;
    if (this.mp3BufferByGen.has(generationId)) {
      this.finalizeMp3Generation(generationId).catch(() => {});
      return;
    }
    // Never enqueue fallback EOS to the PCM worklet for an MP3-handled generation (M26-AUD-H4).
    if (this.mp3HandledGens.has(generationId)) return;
    if (this.eosSentForGen.has(generationId)) return;
    if (this.queue.enqueueEos(generationId)) {
      this._pumpQueue();
    }
  }

  _handleMp3Frame(frame) {
    const genId = frame.generationId;
    if (!Number.isInteger(genId) || genId < 1 || genId < this.queue.minAcceptedGenerationId) {
      this.queue.staleDroppedChunks += 1;
      return { accepted: false, reason: "stale_generation" };
    }
    if (!this.queue.seqTracker.observe(frame.seq)) {
      return { accepted: false, reason: "out_of_order" };
    }
    if (genId < this.queue.activeGenerationId) {
      this.queue.staleDroppedChunks += 1;
      return { accepted: false, reason: "stale_generation" };
    }

    // Cross-codec implicit forward advance for MP3 generations (M26-AUD-M3).
    let implicitAdvanceFrom = null;
    if (genId > this.queue.activeGenerationId) {
      if (this.queue.activeGenerationId > 0) {
        implicitAdvanceFrom = this.queue.activeGenerationId;
        this.queue.fence({ minAcceptedGenerationId: genId });
        this._evictPerGenMaps(genId);
        this.resampler.reset();
        this._stopActiveBufferSource();
        if (this.playbackNode) {
          const immediate = !this.audioContext || this.audioContext.state !== "running";
          this.pendingRampFlush = !immediate;
          this.pendingRampCancelledGenId = immediate ? 0 : implicitAdvanceFrom;
          this.playbackNode.port.postMessage({
            type: "flush",
            connectionEpoch: this.connectionEpoch,
            minAcceptedGenerationId: genId,
            cancelledGenerationId: implicitAdvanceFrom,
            reason: "implicit_advance",
            immediate,
          });
        }
      }
      this.queue.activeGenerationId = genId;
    }

    this.mp3HandledGens.add(genId);

    let entry = this.mp3BufferByGen.get(genId);
    if (!entry) {
      entry = { chunks: [], totalBytes: 0, truncated: false };
      this.mp3BufferByGen.set(genId, entry);
    }

    const payload = frame.payload instanceof Uint8Array ? frame.payload : new Uint8Array(0);
    let overflowed = false;
    if (payload.byteLength > 0) {
      // Stop appending once truncated to prevent splicing non-contiguous MP3 bytes (M26-AUD-M3).
      if (entry.truncated || entry.totalBytes + payload.byteLength > this.maxMp3Bytes) {
        entry.truncated = true;
        overflowed = true;
        if (!this.mp3OverflowWarned.has(genId)) {
          this.mp3OverflowWarned.add(genId);
          this.onTruncation({ generationId: genId, kind: "mp3_buffer_overflow" });
        }
      } else {
        // M26-FA-M2: stop active REST OTP or older AudioBufferSourceNode on accepted newer MP3 audio.
        if (
          this.activeBufferSource !== null &&
          (this.activeBufferSourceIsRestOtp || this.activeBufferSourceGen < genId)
        ) {
          this._stopActiveBufferSource();
        }
        entry.chunks.push(payload.slice());
        entry.totalBytes += payload.byteLength;
        this.lastActiveWsGenerationId = Math.max(this.lastActiveWsGenerationId, genId);
      }
    }

    const hasEos = (frame.flags & FLAG_EOS) !== 0;
    if (hasEos) {
      this.finalizeMp3Generation(genId).catch(() => {});
    }

    return {
      accepted: !overflowed || hasEos,
      overflowed,
      hasEos,
      implicitAdvanceFrom,
    };
  }

  async finalizeMp3Generation(generationId) {
    const entry = this.mp3BufferByGen.get(generationId);
    if (!entry) return false;
    this.mp3BufferByGen.delete(generationId);

    if (entry.totalBytes === 0) {
      this.onMp3Finished({ generationId, played: false, reason: "empty" });
      return false;
    }

    const ctx = this.audioContext || this.unlockOnUserGesture();
    if (!ctx || typeof ctx.decodeAudioData !== "function") {
      this.onMp3Finished({ generationId, played: false, reason: "decode_unavailable" });
      return false;
    }

    const epochAtStart = this.connectionEpoch;
    const merged = concatUint8Arrays(entry.chunks, entry.totalBytes);
    const arrayBuffer = toTransferableBuffer(merged);

    let decoded;
    try {
      decoded = await ctx.decodeAudioData(arrayBuffer);
    } catch (err) {
      // Post-await epoch and generation fence on rejection path too (M26-AUD-M3).
      if (
        this.disposed ||
        this.connectionEpoch !== epochAtStart ||
        generationId < this.queue.minAcceptedGenerationId
      ) {
        return false;
      }
      this.onAudioError({
        code: "mp3_decode_failed",
        message: `Audio decoding failed: ${err?.message || "corrupt or truncated stream"}`,
      });
      this.onMp3Finished({ generationId, played: false, reason: "decode_error" });
      return false;
    }

    // Post-await epoch and generation fence (§13, M26-R1-H5).
    if (
      this.disposed ||
      this.connectionEpoch !== epochAtStart ||
      generationId < this.queue.minAcceptedGenerationId
    ) {
      return false;
    }

    return this._playDecodedBuffer(decoded, generationId);
  }

  async playBase64Audio(
    base64,
    { epoch = this.connectionEpoch, wsGenAtPost, interruptSeqAtPost } = {}
  ) {
    if (this.disposed || typeof base64 !== "string" || base64.length === 0) return false;
    // M26-FA-L7: reject oversized encoded MP3 payloads before calling atob().
    const maxBase64Len = Math.ceil((this.maxMp3Bytes * 4) / 3) + 4;
    if (base64.length > maxBase64Len) return false;
    const ctx = this.audioContext || this.unlockOnUserGesture();
    if (!ctx || typeof ctx.decodeAudioData !== "function") return false;

    const baselineWsGen =
      typeof wsGenAtPost === "number" ? wsGenAtPost : this.lastActiveWsGenerationId;
    const baselineInterruptSeq =
      typeof interruptSeqAtPost === "number" ? interruptSeqAtPost : this.nonOtpInterruptSeq;

    let rawBuf;
    try {
      rawBuf = base64ToArrayBuffer(base64);
    } catch {
      return false;
    }
    if (rawBuf.byteLength > this.maxMp3Bytes) return false;

    let decoded;
    try {
      decoded = await ctx.decodeAudioData(rawBuf);
    } catch {
      return false;
    }

    // M26-FA-H1: suppress REST OTP audio only if disposed, epoch changed, interrupted, or a newer WS gen started.
    if (
      this.disposed ||
      this.connectionEpoch !== epoch ||
      this.lastActiveWsGenerationId > baselineWsGen ||
      this.nonOtpInterruptSeq !== baselineInterruptSeq
    ) {
      return false;
    }

    return this._playDecodedBuffer(decoded, 0, { isRestOtp: true });
  }

  _playDecodedBuffer(decoded, generationId, { isRestOtp = false } = {}) {
    const ctx = this.audioContext;
    if (!ctx || this.disposed) return false;

    this._stopActiveBufferSource();
    const source = ctx.createBufferSource();
    source.buffer = decoded;
    const durationMs =
      typeof decoded?.duration === "number" && Number.isFinite(decoded.duration) && decoded.duration >= 0
        ? Math.round(decoded.duration * 1000)
        : 0;

    if (!this.gainNode) {
      this.gainNode = ctx.createGain();
      this.gainNode.gain.value = 1;
      this.analyserNode = ctx.createAnalyser();
      this.analyserNode.fftSize = 64;
      this.gainNode.connect(this.analyserNode);
      this.analyserNode.connect(ctx.destination);
      this.analyserData = new Uint8Array(this.analyserNode.frequencyBinCount || 32);
    }

    source.connect(this.gainNode);
    this.activeBufferSource = source;
    this.activeBufferSourceGen = generationId;
    this.activeBufferSourceIsRestOtp = Boolean(isRestOtp);
    this.playbackState = "playing";

    source.onended = () => {
      if (this.activeBufferSource !== source) return;
      try {
        source.disconnect();
      } catch {
        /* ignore */
      }
      this.activeBufferSource = null;
      this.activeBufferSourceGen = 0;
      this.activeBufferSourceIsRestOtp = false;
      this.playbackState = "idle";
      this.onMp3Finished({ generationId, played: true, durationMs, isRestOtp });
    };

    // M26-FA-L3: call source.start() BEFORE emitting first_audio_played and return false on throw.
    try {
      source.start();
    } catch {
      try {
        source.onended = null;
        source.disconnect();
      } catch {
        /* ignore */
      }
      this.activeBufferSource = null;
      this.activeBufferSourceGen = 0;
      this.activeBufferSourceIsRestOtp = false;
      this.playbackState = "idle";
      this.onMp3Finished({ generationId, played: false, reason: "start_failed", isRestOtp });
      return false;
    }

    if (!isRestOtp && generationId > 0) {
      this.lastActiveWsGenerationId = Math.max(this.lastActiveWsGenerationId, generationId);
      this.onFirstAudioPlayed({
        connectionEpoch: this.connectionEpoch,
        generationId,
        renderedSamples: 0,
        contextTime: ctx.currentTime || 0,
        bufferedSamples: 0,
        lastProcessedPushSeq: this.queue.nextPushSeq,
      });
    }
    return true;
  }

  _stopActiveBufferSource() {
    const source = this.activeBufferSource;
    if (!source) return;
    this.activeBufferSource = null;
    this.activeBufferSourceGen = 0;
    this.activeBufferSourceIsRestOtp = false;
    try {
      source.onended = null;
      source.stop();
    } catch {
      /* already stopped */
    }
    try {
      source.disconnect();
    } catch {
      /* ignore */
    }
  }

  _evictPerGenMaps(minGen) {
    for (const genId of this.eosSentForGen) {
      if (genId < minGen) this.eosSentForGen.delete(genId);
    }
    for (const genId of this.renderedSamplesByGen.keys()) {
      if (genId < minGen) this.renderedSamplesByGen.delete(genId);
    }
    for (const genId of this.mp3BufferByGen.keys()) {
      if (genId < minGen) this.mp3BufferByGen.delete(genId);
    }
    for (const genId of this.mp3HandledGens) {
      if (genId < minGen) this.mp3HandledGens.delete(genId);
    }
    for (const genId of this.mp3OverflowWarned) {
      if (genId < minGen) this.mp3OverflowWarned.delete(genId);
    }
  }

  cancelAndFlush({
    activeGenerationId = null,
    cancelledGenerationId = null,
    minAcceptedGenerationId = null,
    reason = "response_interrupted",
    immediateOverride = null,
  } = {}) {
    const prevMinAccepted = this.queue.minAcceptedGenerationId;
    const result = this.queue.fence({
      activeGenerationId,
      cancelledGenerationId,
      minAcceptedGenerationId,
    });

    // Guarantee #8: duplicate/stale cancelAndFlush must not disrupt active Turn N+1 (M26-AUD-H2).
    // M26-FA-M1: preserve REST OTP AudioBufferSourceNode across otp_submitted / otp_submit echoes.
    const isOtpCancelEcho = reason === "otp_submitted" || reason === "otp_submit";
    const hasStaleBufferSource =
      this.activeBufferSource !== null &&
      (this.activeBufferSourceIsRestOtp
        ? !isOtpCancelEcho
        : this.activeBufferSourceGen > 0 &&
          this.activeBufferSourceGen < result.minAcceptedGenerationId);
    const hasStaleMp3Buffer =
      cancelledGenerationId != null && this.mp3BufferByGen.has(cancelledGenerationId);
    const hasValidActivePlayback =
      (this.queue.activeGenerationId > 0 &&
        this.queue.activeGenerationId >= result.minAcceptedGenerationId) ||
      (this.activeBufferSource !== null &&
        ((this.activeBufferSourceIsRestOtp && isOtpCancelEcho) ||
          (!this.activeBufferSourceIsRestOtp &&
            this.activeBufferSourceGen > 0 &&
            this.activeBufferSourceGen >= result.minAcceptedGenerationId)));
    if (
      immediateOverride === null &&
      !hasStaleBufferSource &&
      (hasValidActivePlayback ||
        (!result.changed &&
          !hasStaleMp3Buffer &&
          (cancelledGenerationId == null || cancelledGenerationId < prevMinAccepted)))
    ) {
      if (result.changed || hasStaleMp3Buffer) {
        this._evictPerGenMaps(result.minAcceptedGenerationId);
        if (result.changed && this.playbackNode) {
          // M26-FA-M4: silent fenceOnly update avoids spurious flushed on active MP3/Turn N+1.
          this.playbackNode.port.postMessage({
            type: "flush",
            connectionEpoch: this.connectionEpoch,
            minAcceptedGenerationId: result.minAcceptedGenerationId,
            cancelledGenerationId: cancelledGenerationId ?? 0,
            reason,
            immediate: false,
            fenceOnly: true,
          });
        }
      }
      return {
        ...result,
        immediate: false,
        noop: true,
      };
    }

    if (!isOtpCancelEcho) {
      this.nonOtpInterruptSeq += 1;
    }
    this._evictPerGenMaps(result.minAcceptedGenerationId);
    this.resampler.reset();
    if (hasStaleBufferSource) {
      this._stopActiveBufferSource();
    }
    if (!this.activeBufferSource) {
      this.playbackState = "idle";
    }

    const immediate =
      immediateOverride !== null
        ? Boolean(immediateOverride)
        : !this.audioContext || this.audioContext.state !== "running";

    if (this.playbackNode) {
      this.pendingRampFlush = !immediate;
      this.pendingRampCancelledGenId = immediate ? 0 : (cancelledGenerationId ?? 0);
      this.playbackNode.port.postMessage({
        type: "flush",
        connectionEpoch: this.connectionEpoch,
        minAcceptedGenerationId: result.minAcceptedGenerationId,
        cancelledGenerationId: cancelledGenerationId ?? 0,
        reason,
        immediate,
      });
    } else {
      this.pendingRampFlush = false;
      this.pendingRampCancelledGenId = 0;
    }

    return {
      ...result,
      immediate,
    };
  }

  resetEpoch(connectionEpoch, initialGenerationId = 0) {
    this.connectionEpoch = Number.isInteger(connectionEpoch) ? connectionEpoch : this.connectionEpoch + 1;
    this.queue.resetEpoch(this.connectionEpoch, initialGenerationId);
    this.resampler.reset(24000, this.audioContext?.sampleRate || 48000);
    this._stopActiveBufferSource();
    this._resolveFlushWaiters();
    this.eosSentForGen.clear();
    this.renderedSamplesByGen.clear();
    this.mp3BufferByGen.clear();
    this.mp3HandledGens.clear();
    this.mp3OverflowWarned.clear();
    this.pendingRampFlush = false;
    this.pendingRampCancelledGenId = 0;
    this.lastActiveWsGenerationId = 0;
    this.nonOtpInterruptSeq = 0;
    this.playbackState = "idle";

    if (this.playbackNode) {
      this.playbackNode.port.postMessage({
        type: "reset",
        connectionEpoch: this.connectionEpoch,
        initialGenerationId,
      });
    }
    if (this.captureNode) {
      this.captureNode.port.postMessage({
        type: "config",
        connectionEpoch: this.connectionEpoch,
        targetSampleRate: 16000,
        frameSamples: 512,
        lowPassHz: 7200,
        enabled: this.captureEnabled,
      });
    }
  }

  async startCapture() {
    if (this.disposed) return false;
    if (this.captureNode) {
      this.setCaptureEnabled(true);
      return true;
    }
    if (this.captureInitPromise) return this.captureInitPromise;

    const ctx = this.audioContext || this.unlockOnUserGesture();
    if (!ctx) return false;
    if (!this.mediaDevices?.getUserMedia) {
      this.onAudioError({
        code: "mic_unsupported",
        message: "Microphone capture requires a supported browser over HTTPS or localhost.",
      });
      return false;
    }
    if (!ctx.audioWorklet || !this.AudioWorkletNodeCtor) {
      this.onAudioError({
        code: "worklet_unsupported",
        message: "AudioWorklet is unavailable for microphone capture.",
      });
      return false;
    }

    const startEpoch = this.captureStartEpoch;
    const initPromise = (async () => {
      let stream;
      try {
        stream = await this.mediaDevices.getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
      } catch (err) {
        if (!this.disposed && this.audioContext === ctx && this.captureStartEpoch === startEpoch) {
          const name = err?.name || "";
          const message =
            name === "NotAllowedError"
              ? "Microphone permission was denied. Please allow access and try again."
              : name === "NotFoundError"
                ? "No microphone was found on this device."
                : `Could not access microphone: ${err?.message || "unknown error"}`;
          this.onAudioError({ code: name || "mic_error", message });
        }
        return false;
      }

      if (this.disposed || this.audioContext !== ctx || this.captureStartEpoch !== startEpoch) {
        for (const track of stream.getTracks?.() || []) {
          track.stop();
        }
        return false;
      }

      try {
        await loadWorkletModuleCached(ctx, this.captureWorkletUrl);
      } catch (err) {
        for (const track of stream.getTracks?.() || []) {
          track.stop();
        }
        if (!this.disposed && this.audioContext === ctx && this.captureStartEpoch === startEpoch) {
          this.onAudioError({
            code: "capture_worklet_load_failed",
            message: `Could not load capture audio module: ${err?.message || "unknown error"}`,
          });
        }
        return false;
      }

      if (this.disposed || this.audioContext !== ctx || this.captureStartEpoch !== startEpoch) {
        for (const track of stream.getTracks?.() || []) {
          track.stop();
        }
        return false;
      }

      const tracks = stream.getAudioTracks?.() || stream.getTracks?.() || [];
      for (const track of tracks) {
        track.onended = () => {
          if (this.disposed) return;
          this.stopCapture();
          this.onCaptureEnded();
        };
      }

      let source;
      let captureNode;
      try {
        source = ctx.createMediaStreamSource(stream);
        captureNode = new this.AudioWorkletNodeCtor(ctx, "pcm-capture-processor", {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          outputChannelCount: [1],
          processorOptions: {
            connectionEpoch: this.connectionEpoch,
            targetSampleRate: 16000,
            frameSamples: 512,
            lowPassHz: 7200,
            enabled: true,
          },
        });
      } catch (err) {
        try {
          source?.disconnect();
        } catch {
          /* ignore */
        }
        for (const track of tracks) {
          track.onended = null;
          track.stop();
        }
        this.onAudioError({
          code: "capture_worklet_load_failed",
          message: `Could not initialize microphone processor: ${err?.message || "unknown error"}`,
        });
        return false;
      }

      // Muted pull sink guarantees browsers continuously invoke capture process() (§4.2).
      const mutedSink = ctx.createGain();
      mutedSink.gain.value = 0;

      source.connect(captureNode);
      captureNode.connect(mutedSink);
      mutedSink.connect(ctx.destination);

      captureNode.onprocessorerror = () => {
        if (this.disposed || this.captureNode !== captureNode) return;
        this.stopCapture();
        this.onAudioError({
          code: "capture_processor_error",
          message: "Microphone capture engine encountered an error; please tap the mic to retry.",
        });
      };

      captureNode.port.onmessage = (event) => {
        if (this.disposed || this.captureNode !== captureNode) return;
        const msg = event.data;
        if (!msg || typeof msg !== "object" || msg.connectionEpoch !== this.connectionEpoch) return;
        if (msg.type === "frame" && msg.samplesBuffer) {
          this.onCaptureFrame(msg.samplesBuffer);
        } else if (msg.type === "level") {
          this.onCaptureLevel(msg.rms);
        } else if (msg.type === "flush_ack") {
          this._resolveFlushWaiters(
            typeof msg.flushSeq === "number" && Number.isInteger(msg.flushSeq)
              ? msg.flushSeq
              : null
          );
        } else if (msg.type === "error") {
          this.onAudioError({ code: msg.code || "capture_error", message: msg.message || "Capture error" });
        }
      };

      this.mediaStream = stream;
      this.mediaStreamSource = source;
      this.captureNode = captureNode;
      this.mutedSink = mutedSink;
      this.captureEnabled = true;
      return true;
    })().finally(() => {
      if (this.captureInitPromise === initPromise) {
        this.captureInitPromise = null;
      }
    });
    this.captureInitPromise = initPromise;

    return initPromise;
  }

  setCaptureEnabled(enabled) {
    this.captureEnabled = Boolean(enabled);
    if (!this.captureNode) return;
    this.captureNode.port.postMessage({
      type: "set_enabled",
      connectionEpoch: this.connectionEpoch,
      enabled: this.captureEnabled,
    });
  }

  flushCapture(reason = "audio_input_end", { disableAfterFlush = false, flushSeq = 0 } = {}) {
    if (disableAfterFlush) {
      this.captureEnabled = false;
    }
    if (!this.captureNode) return;
    this.captureNode.port.postMessage({
      type: "flush",
      connectionEpoch: this.connectionEpoch,
      reason,
      disableAfterFlush: Boolean(disableAfterFlush),
      flushSeq,
    });
  }

  flushCaptureAndWait(
    reason = "audio_input_end",
    timeoutMs = 150,
    { disableAfterFlush = false } = {}
  ) {
    if (!this.captureNode) {
      if (disableAfterFlush) this.captureEnabled = false;
      return Promise.resolve(false);
    }
    // M26-FA-L5: correlated flushSeq waiters with timeout eviction and atomic disableAfterFlush.
    this.nextCaptureFlushSeq += 1;
    const flushSeq = this.nextCaptureFlushSeq;
    return new Promise((resolve) => {
      let settled = false;
      const timer = this.setTimeoutFn(() => {
        if (settled) return;
        settled = true;
        this.flushAckWaiters.delete(flushSeq);
        resolve(false);
      }, timeoutMs);
      this.flushAckWaiters.set(flushSeq, (acked) => {
        if (settled) return;
        settled = true;
        this.clearTimeoutFn(timer);
        resolve(Boolean(acked));
      });
      this.flushCapture(reason, { disableAfterFlush, flushSeq });
    });
  }

  stopCapture() {
    this.captureStartEpoch += 1;
    this.captureEnabled = false;
    this._resolveFlushWaiters();
    const stream = this.mediaStream;
    this.mediaStream = null;
    if (stream) {
      const tracks = stream.getTracks?.() || [];
      for (const track of tracks) {
        try {
          track.onended = null;
          track.stop();
        } catch {
          /* ignore */
        }
      }
    }

    try {
      this.mediaStreamSource?.disconnect();
    } catch {
      /* ignore */
    }
    try {
      this.mutedSink?.disconnect();
    } catch {
      /* ignore */
    }
    this.mediaStreamSource = null;
    this.mutedSink = null;

    const node = this.captureNode;
    this.captureNode = null;
    if (node) {
      try {
        node.onprocessorerror = null;
        node.port.onmessage = null;
        node.port.postMessage({ type: "shutdown", connectionEpoch: this.connectionEpoch });
        node.port.close?.();
      } catch {
        /* ignore */
      }
      try {
        node.disconnect();
      } catch {
        /* ignore */
      }
    }
  }

  getOutputAudioLevel() {
    if (!this.analyserNode || !this.analyserData || this.playbackState !== "playing") {
      return 0;
    }
    try {
      this.analyserNode.getByteFrequencyData(this.analyserData);
      let sum = 0;
      for (let i = 0; i < this.analyserData.length; i += 1) {
        sum += this.analyserData[i];
      }
      const avg = this.analyserData.length ? sum / (this.analyserData.length * 255) : 0;
      return Math.min(1, avg * 2.2);
    } catch {
      return 0;
    }
  }

  getPlayedMs(generationId) {
    const samples = this.renderedSamplesByGen.get(generationId) || 0;
    const sr = this.audioContext?.sampleRate || 48000;
    return Math.round((samples / sr) * 1000);
  }

  getDiagnostics() {
    const baseLatencyMs =
      typeof this.audioContext?.baseLatency === "number"
        ? Math.round(this.audioContext.baseLatency * 1000)
        : null;
    const outputLatencyMs =
      typeof this.audioContext?.outputLatency === "number"
        ? Math.round(this.audioContext.outputLatency * 1000)
        : null;
    return {
      ...this.queue.getDiagnostics(),
      underrunCount: this.underrunCount,
      totalDroppedSamples: this.totalDroppedSamples,
      baseLatencyMs,
      outputLatencyMs,
      playbackState: this.playbackState,
    };
  }

  dispose() {
    this.disposed = true;
    this.captureInitPromise = null;
    this.playbackInitPromise = null;
    // Send shutdown to both worklets BEFORE advancing connectionEpoch so they accept it (M26-AUD-H3).
    this.stopCapture();
    this._stopActiveBufferSource();
    this._teardownPlaybackNode();
    this.connectionEpoch += 1;
    this.queue.resetEpoch(this.connectionEpoch, 0);
    this.eosSentForGen.clear();
    this.renderedSamplesByGen.clear();
    this.mp3BufferByGen.clear();
    this.mp3HandledGens.clear();
    this.mp3OverflowWarned.clear();

    const ctx = this.audioContext;
    this.audioContext = null;
    if (ctx) {
      try {
        ctx.onstatechange = null;
        Promise.resolve(ctx.close()).catch(() => {});
      } catch {
        /* ignore */
      }
    }
    this.playbackState = "idle";
  }
}
