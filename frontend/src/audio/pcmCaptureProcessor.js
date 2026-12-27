/**
 * Self-contained, zero-import AudioWorklet processor for continuous 16 kHz mono
 * PCM16 LE microphone capture with 2-pole Butterworth low-pass anti-aliasing filter
 * (Decisions D3 & D4). Exports PCMCaptureEngine for deterministic Node Vitest testing.
 */

export class PCMCaptureEngine {
  constructor(options = {}) {
    this.inputSampleRate =
      typeof options.inputSampleRate === "number" &&
      Number.isFinite(options.inputSampleRate) &&
      options.inputSampleRate > 0
        ? options.inputSampleRate
        : 48000;
    this.targetSampleRate =
      typeof options.targetSampleRate === "number" &&
      Number.isFinite(options.targetSampleRate) &&
      options.targetSampleRate > 0
        ? options.targetSampleRate
        : 16000;
    this.frameSamples =
      typeof options.frameSamples === "number" && Number.isInteger(options.frameSamples) && options.frameSamples > 0
        ? options.frameSamples
        : 512;
    this.lowPassHz =
      typeof options.lowPassHz === "number" && Number.isFinite(options.lowPassHz) && options.lowPassHz > 0
        ? options.lowPassHz
        : 7200;
    this.enabled = options.enabled !== undefined ? Boolean(options.enabled) : true;
    this.connectionEpoch = Number.isInteger(options.connectionEpoch) ? options.connectionEpoch : 0;
    this.postMessage = typeof options.postMessage === "function" ? options.postMessage : () => {};

    this.shutdownFlag = false;
    this.frameBuffer = new ArrayBuffer(this.frameSamples * 2);
    this.frameView = new DataView(this.frameBuffer);
    this.frameOffset = 0;

    this.monoScratch = new Float32Array(128);
    this.hasStarted = false;
    this.prevSample = 0;
    this.pos = 0;
    this.ratio = this.inputSampleRate / this.targetSampleRate;

    // Direct Form II Transposed 2-pole Butterworth biquad state
    this.b0 = 1;
    this.b1 = 0;
    this.b2 = 0;
    this.a1 = 0;
    this.a2 = 0;
    this.z1 = 0;
    this.z2 = 0;
    this._updateFilterCoeffs();

    this.levelIntervalSamples = Math.max(128, Math.round(this.inputSampleRate * 0.1));
    this.levelSamplesAccum = 0;
    this.levelSquareSum = 0;
  }

  _updateFilterCoeffs() {
    if (this.inputSampleRate <= this.targetSampleRate) {
      this.useFilter = false;
      this.z1 = 0;
      this.z2 = 0;
      return;
    }
    const maxSafeCutoff = 0.49 * this.inputSampleRate;
    const fc = this.lowPassHz < maxSafeCutoff ? this.lowPassHz : maxSafeCutoff;
    const w0 = (2 * Math.PI * fc) / this.inputSampleRate;
    const cosW0 = Math.cos(w0);
    const sinW0 = Math.sin(w0);
    const q = Math.SQRT1_2;
    const alpha = sinW0 / (2 * q);
    const a0 = 1 + alpha;

    this.b0 = ((1 - cosW0) / 2) / a0;
    this.b1 = (1 - cosW0) / a0;
    this.b2 = this.b0;
    this.a1 = (-2 * cosW0) / a0;
    this.a2 = (1 - alpha) / a0;
    this.useFilter = true;
    this.z1 = 0;
    this.z2 = 0;
  }

  _resetStreamState() {
    this.frameOffset = 0;
    this.hasStarted = false;
    this.prevSample = 0;
    this.pos = 0;
    this.z1 = 0;
    this.z2 = 0;
    this.levelSamplesAccum = 0;
    this.levelSquareSum = 0;
  }

  _pushTargetSample(rawSample) {
    const clean = Number.isFinite(rawSample) ? rawSample : 0;
    const clamped = clean < -1 ? -1 : clean > 1 ? 1 : clean;
    const scaled = Math.round(clamped * (clamped < 0 ? 32768 : 32767));
    const int16 = scaled < -32768 ? -32768 : scaled > 32767 ? 32767 : scaled;
    this.frameView.setInt16(this.frameOffset * 2, int16, true);
    this.frameOffset += 1;

    if (this.frameOffset === this.frameSamples) {
      const outBuffer = this.frameBuffer.slice(0);
      this.frameOffset = 0;
      this.postMessage(
        {
          type: "frame",
          connectionEpoch: this.connectionEpoch,
          samplesBuffer: outBuffer,
        },
        [outBuffer]
      );
    }
  }

  _flushZeroPaddedTail() {
    if (this.frameOffset <= 0) return;
    while (this.frameOffset < this.frameSamples) {
      this.frameView.setInt16(this.frameOffset * 2, 0, true);
      this.frameOffset += 1;
    }
    const outBuffer = this.frameBuffer.slice(0);
    this.frameOffset = 0;
    this.postMessage(
      {
        type: "frame",
        connectionEpoch: this.connectionEpoch,
        samplesBuffer: outBuffer,
      },
      [outBuffer]
    );
  }

  handleMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    if (this.shutdownFlag) return;

    const { type } = msg;
    if (type === "config") {
      if (Number.isInteger(msg.connectionEpoch)) {
        this.connectionEpoch = msg.connectionEpoch;
      }
      if (
        typeof msg.targetSampleRate === "number" &&
        Number.isFinite(msg.targetSampleRate) &&
        msg.targetSampleRate > 0
      ) {
        this.targetSampleRate = msg.targetSampleRate;
      }
      if (
        typeof msg.frameSamples === "number" &&
        Number.isInteger(msg.frameSamples) &&
        msg.frameSamples > 0 &&
        msg.frameSamples !== this.frameSamples
      ) {
        this.frameSamples = msg.frameSamples;
        this.frameBuffer = new ArrayBuffer(this.frameSamples * 2);
        this.frameView = new DataView(this.frameBuffer);
        this.frameOffset = 0;
      }
      if (typeof msg.lowPassHz === "number" && Number.isFinite(msg.lowPassHz) && msg.lowPassHz > 0) {
        this.lowPassHz = msg.lowPassHz;
      }
      if (typeof msg.enabled === "boolean") {
        this.enabled = msg.enabled;
      }
      this.ratio = this.inputSampleRate / this.targetSampleRate;
      this._updateFilterCoeffs();
      this._resetStreamState();
      return;
    }

    if (msg.connectionEpoch !== this.connectionEpoch) return;

    if (type === "set_enabled") {
      const nextEnabled = Boolean(msg.enabled);
      if (this.enabled && !nextEnabled) {
        this._resetStreamState();
      }
      this.enabled = nextEnabled;
      return;
    }

    if (type === "flush") {
      const reason = typeof msg.reason === "string" ? msg.reason : "cancel";
      const flushSeq =
        typeof msg.flushSeq === "number" && Number.isInteger(msg.flushSeq) ? msg.flushSeq : 0;
      if (reason === "audio_input_end") {
        this._flushZeroPaddedTail();
        this._resetStreamState();
      } else {
        // mute / cancel / unknown: discard partial tail
        this._resetStreamState();
      }
      // Atomic disable prevents frames emitting between flush_ack and set_enabled(false) (M26-FA-L5).
      if (msg.disableAfterFlush === true) {
        this.enabled = false;
      }
      this.postMessage({
        type: "flush_ack",
        connectionEpoch: this.connectionEpoch,
        reason,
        flushSeq,
      });
      return;
    }

    if (type === "shutdown") {
      this._resetStreamState();
      this.enabled = false;
      this.shutdownFlag = true;
    }
  }

  process(inputs) {
    if (this.shutdownFlag) return false;
    if (!this.enabled) return true;

    const inputChannels = inputs && inputs[0];
    if (!inputChannels || inputChannels.length === 0) return true;
    const ch0 = inputChannels[0];
    const n = ch0 ? ch0.length : 0;
    if (n === 0) return true;

    if (this.monoScratch.length < n) {
      this.monoScratch = new Float32Array(n);
    }

    const numChannels = inputChannels.length;
    const invChannels = 1 / numChannels;

    // Mono downmix + non-finite sanitization + clamp + optional 2-pole Butterworth LPF.
    for (let i = 0; i < n; i += 1) {
      let sum = 0;
      for (let ch = 0; ch < numChannels; ch += 1) {
        const channelData = inputChannels[ch];
        const raw = channelData ? channelData[i] : 0;
        sum += Number.isFinite(raw) ? raw : 0;
      }
      let sample = sum * invChannels;
      if (sample < -1) sample = -1;
      else if (sample > 1) sample = 1;

      this.levelSquareSum += sample * sample;
      this.levelSamplesAccum += 1;

      if (this.useFilter) {
        const y = this.b0 * sample + this.z1;
        const nextZ1 = this.b1 * sample - this.a1 * y + this.z2;
        const nextZ2 = this.b2 * sample - this.a2 * y;
        if (Number.isFinite(y) && Number.isFinite(nextZ1) && Number.isFinite(nextZ2)) {
          this.z1 = nextZ1;
          this.z2 = nextZ2;
          sample = y;
        } else {
          this.z1 = 0;
          this.z2 = 0;
          sample = 0;
        }
      }

      this.monoScratch[i] = sample;
    }

    if (this.levelSamplesAccum >= this.levelIntervalSamples) {
      const rms = Math.sqrt(this.levelSquareSum / this.levelSamplesAccum);
      this.levelSamplesAccum = 0;
      this.levelSquareSum = 0;
      this.postMessage({
        type: "level",
        connectionEpoch: this.connectionEpoch,
        rms: Number.isFinite(rms) ? rms : 0,
      });
    }

    if (this.inputSampleRate === this.targetSampleRate) {
      for (let i = 0; i < n; i += 1) {
        this._pushTargetSample(this.monoScratch[i]);
      }
      this.prevSample = this.monoScratch[n - 1];
      this.hasStarted = true;
      this.pos = 0;
      return true;
    }

    if (!this.hasStarted) {
      this.prevSample = this.monoScratch[0];
      this.pos = 0;
      this.hasStarted = true;
    }

    let pos = this.pos;
    while (pos <= n - 1) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = idx < 0 ? this.prevSample : this.monoScratch[idx];
      const s1 = idx + 1 < n ? this.monoScratch[idx + 1] : s0;
      this._pushTargetSample(s0 + (s1 - s0) * frac);
      pos += this.ratio;
    }

    this.prevSample = this.monoScratch[n - 1];
    this.pos = pos - n;
    return true;
  }
}

if (typeof AudioWorkletProcessor !== "undefined" && typeof registerProcessor === "function") {
  class PCMCaptureWorkletProcessor extends AudioWorkletProcessor {
    constructor(options) {
      super();
      const processorOptions = (options && options.processorOptions) || {};
      this.engine = new PCMCaptureEngine({
        inputSampleRate: typeof sampleRate === "number" ? sampleRate : 48000,
        targetSampleRate: processorOptions.targetSampleRate ?? 16000,
        frameSamples: processorOptions.frameSamples ?? 512,
        lowPassHz: processorOptions.lowPassHz ?? 7200,
        enabled: processorOptions.enabled !== undefined ? Boolean(processorOptions.enabled) : true,
        connectionEpoch: processorOptions.connectionEpoch ?? 0,
        postMessage: (msg, transfer) => this.port.postMessage(msg, transfer),
      });
      this.port.onmessage = (event) => this.engine.handleMessage(event.data);
    }

    process(inputs) {
      return this.engine.process(inputs);
    }
  }

  registerProcessor("pcm-capture-processor", PCMCaptureWorkletProcessor);
}
