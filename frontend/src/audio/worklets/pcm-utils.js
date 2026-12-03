// Audio helpers shared by the capture worklet and the page. Pure functions: no browser globals in this file,
// so the unit tests can import it directly. Formats: the server wants 16 kHz 16-bit mono PCM and sends back
// 24 kHz 16-bit mono PCM.

export const TARGET_SAMPLE_RATE = 16000;

/** One float sample (-1..1) as a signed 16-bit integer, clamped. */
export function floatToInt16(sample) {
  const clamped = Math.max(-1, Math.min(1, sample));
  return clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
}

/** 16-bit PCM samples as floats (-1..1), the format the audio engine plays. */
export function pcm16ToFloat32(int16) {
  const out = new Float32Array(int16.length);
  for (let i = 0; i < int16.length; i += 1) {
    out[i] = int16[i] / 32768;
  }
  return out;
}

/**
 * Turns the microphone's samples (any rate, usually 44.1 or 48 kHz) into chunks of 16 kHz 16-bit PCM.
 * Each chunk is `chunkMs` long (50 ms by default, inside the 50-100 ms the model recommends). Downsampling
 * averages the input samples that fall into each output sample, which also works as a simple low-pass filter.
 */
export class Pcm16Chunker {
  constructor(inputRate, outputRate = TARGET_SAMPLE_RATE, chunkMs = 50) {
    this.ratio = inputRate / outputRate;
    this.outSamples = Math.round((outputRate * chunkMs) / 1000);
    this.inSamples = Math.round(this.outSamples * this.ratio);
    this.buffer = new Float32Array(this.inSamples);
    this.filled = 0;
  }

  /** Adds a frame of float samples. Returns the chunks (Int16Array) that are complete now, possibly none. */
  push(frame) {
    const chunks = [];
    let offset = 0;
    while (offset < frame.length) {
      const count = Math.min(frame.length - offset, this.inSamples - this.filled);
      this.buffer.set(frame.subarray(offset, offset + count), this.filled);
      this.filled += count;
      offset += count;
      if (this.filled === this.inSamples) {
        chunks.push(this._convert());
        this.filled = 0;
      }
    }
    return chunks;
  }

  _convert() {
    const out = new Int16Array(this.outSamples);
    for (let i = 0; i < this.outSamples; i += 1) {
      const start = Math.floor(i * this.ratio);
      const end = Math.max(start + 1, Math.min(this.inSamples, Math.floor((i + 1) * this.ratio)));
      let sum = 0;
      for (let j = start; j < end; j += 1) {
        sum += this.buffer[j];
      }
      out[i] = floatToInt16(sum / (end - start));
    }
    return out;
  }
}
