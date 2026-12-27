/**
 * PCM16 little-endian codec, standalone transferable buffer helper, and stateful
 * LinearResampler with chunk-0 onset initialization (Decision D4).
 */

export const isLittleEndianHost = (() => {
  const probe = new Uint16Array([0x00ff]);
  return new Uint8Array(probe.buffer)[0] === 0xff;
})();

function toUint8View(input) {
  if (input instanceof Uint8Array) return input;
  if (input instanceof ArrayBuffer) return new Uint8Array(input);
  if (ArrayBuffer.isView(input)) {
    return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  }
  throw new RangeError("PCM16 input must be an ArrayBuffer or TypedArray.");
}

export function validatePcm16Bytes(input) {
  const view = toUint8View(input);
  if (view.byteLength % 2 !== 0) {
    throw new RangeError(`PCM16 byte length must be even, got ${view.byteLength}.`);
  }
  return view;
}

export function decodePcm16LeToFloat32(input) {
  const bytes = validatePcm16Bytes(input);
  const sampleCount = bytes.byteLength / 2;
  const output = new Float32Array(sampleCount);
  if (sampleCount === 0) return output;

  if (isLittleEndianHost && bytes.byteOffset % 2 === 0) {
    const int16 = new Int16Array(bytes.buffer, bytes.byteOffset, sampleCount);
    for (let i = 0; i < sampleCount; i += 1) {
      const normalized = int16[i] / 32768;
      output[i] = normalized < -1 ? -1 : normalized > 1 ? 1 : normalized;
    }
    return output;
  }

  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  for (let i = 0; i < sampleCount; i += 1) {
    const sample = view.getInt16(i * 2, true);
    const normalized = sample / 32768;
    output[i] = normalized < -1 ? -1 : normalized > 1 ? 1 : normalized;
  }
  return output;
}

export function encodeFloat32ToPcm16Le(floatSamples) {
  const length = floatSamples?.length ?? 0;
  const out = new Uint8Array(length * 2);
  if (length === 0) return out;

  const view = new DataView(out.buffer, out.byteOffset, out.byteLength);
  for (let i = 0; i < length; i += 1) {
    const raw = floatSamples[i];
    const clean = Number.isFinite(raw) ? raw : 0;
    const clamped = clean < -1 ? -1 : clean > 1 ? 1 : clean;
    const scaled = Math.round(clamped * (clamped < 0 ? 32768 : 32767));
    const int16 = scaled < -32768 ? -32768 : scaled > 32767 ? 32767 : scaled;
    view.setInt16(i * 2, int16, true);
  }
  return out;
}

/**
 * Guarantee standalone ArrayBuffer ownership before transferring via MessagePort,
 * preventing accidental detachment of sibling views in a shared buffer.
 */
export function toTransferableBuffer(view) {
  if (view instanceof ArrayBuffer) return view;
  if (!ArrayBuffer.isView(view)) {
    throw new TypeError("toTransferableBuffer expects a TypedArray or ArrayBuffer.");
  }
  if (view.byteOffset === 0 && view.byteLength === view.buffer.byteLength) {
    return view.buffer;
  }
  return view.buffer.slice(view.byteOffset, view.byteOffset + view.byteLength);
}

function validateRate(name, rate) {
  if (typeof rate !== "number" || !Number.isFinite(rate) || rate <= 0) {
    throw new RangeError(`${name} must be a positive finite number, got ${String(rate)}.`);
  }
}

export class LinearResampler {
  constructor(srcRate, dstRate) {
    validateRate("srcRate", srcRate);
    validateRate("dstRate", dstRate);
    this.srcRate = srcRate;
    this.dstRate = dstRate;
    this.ratio = srcRate / dstRate;
    this.hasStarted = false;
    this.prevSample = 0;
    this.pos = 0;
  }

  reset(srcRate = this.srcRate, dstRate = this.dstRate) {
    validateRate("srcRate", srcRate);
    validateRate("dstRate", dstRate);
    this.srcRate = srcRate;
    this.dstRate = dstRate;
    this.ratio = srcRate / dstRate;
    this.hasStarted = false;
    this.prevSample = 0;
    this.pos = 0;
  }

  setRates(srcRate, dstRate) {
    validateRate("srcRate", srcRate);
    validateRate("dstRate", dstRate);
    if (srcRate !== this.srcRate || dstRate !== this.dstRate) {
      this.reset(srcRate, dstRate);
    }
  }

  process(input) {
    const n = input?.length ?? 0;
    if (n === 0) return new Float32Array(0);

    // Identity fast path returns a standalone sanitized Float32Array copy.
    if (this.srcRate === this.dstRate) {
      const out = new Float32Array(n);
      for (let i = 0; i < n; i += 1) {
        const s = input[i];
        out[i] = Number.isFinite(s) ? s : 0;
      }
      this.prevSample = out[n - 1];
      this.hasStarted = true;
      this.pos = 0;
      return out;
    }

    const first = Number.isFinite(input[0]) ? input[0] : 0;
    if (!this.hasStarted) {
      // Chunk-0 onset fix: initialize prevSample to input[0] to prevent half-amplitude click.
      this.prevSample = first;
      this.pos = 0;
      this.hasStarted = true;
    }

    const maxOut = Math.max(0, Math.floor((n - 1 - this.pos) / this.ratio) + 1);
    const out = new Float32Array(maxOut);
    let writeIdx = 0;
    let pos = this.pos;

    while (pos <= n - 1 && writeIdx < maxOut) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const raw0 = idx < 0 ? this.prevSample : input[idx];
      const s0 = Number.isFinite(raw0) ? raw0 : 0;
      const raw1 = idx + 1 < n ? input[idx + 1] : s0;
      const s1 = Number.isFinite(raw1) ? raw1 : s0;
      out[writeIdx] = s0 + (s1 - s0) * frac;
      writeIdx += 1;
      pos += this.ratio;
    }

    const last = Number.isFinite(input[n - 1]) ? input[n - 1] : 0;
    this.prevSample = last;
    this.pos = pos - n;

    return writeIdx === out.length ? out : out.slice(0, writeIdx);
  }
}
