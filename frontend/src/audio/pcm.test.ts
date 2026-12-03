import { describe, expect, it } from "vitest";

import { floatToInt16, Pcm16Chunker, pcm16ToFloat32 } from "./worklets/pcm-utils.js";

function feed(chunker: InstanceType<typeof Pcm16Chunker>, totalSamples: number, value: number, frameSize = 128) {
  const chunks: Int16Array[] = [];
  for (let sent = 0; sent < totalSamples; sent += frameSize) {
    chunks.push(...chunker.push(new Float32Array(frameSize).fill(value)));
  }
  return chunks;
}

describe("floatToInt16", () => {
  it("maps full scale and silence, and clamps what is out of range", () => {
    expect(floatToInt16(0)).toBe(0);
    expect(floatToInt16(1)).toBe(32767);
    expect(floatToInt16(-1)).toBe(-32768);
    expect(floatToInt16(3)).toBe(32767);
    expect(floatToInt16(-3)).toBe(-32768);
  });
});

describe("pcm16ToFloat32", () => {
  it("is the inverse within one step", () => {
    const back = pcm16ToFloat32(new Int16Array([0, 16384, -32768]));
    expect(back[0]).toBe(0);
    expect(back[1]).toBeCloseTo(0.5, 4);
    expect(back[2]).toBe(-1);
  });
});

describe("Pcm16Chunker", () => {
  it("makes 50 ms chunks of 800 samples from a 48 kHz microphone", () => {
    const chunker = new Pcm16Chunker(48000);

    // 1 second of audio = 20 chunks of 50 ms (the last frame of the second may leave a few samples over)
    const chunks = feed(chunker, 48000, 0.5);

    expect(chunks.length).toBe(20);
    expect(chunks.every((chunk) => chunk.length === 800)).toBe(true);
    expect(chunks[0][0]).toBeCloseTo(16384, -1);
  });

  it("works for 44.1 kHz, where the input does not divide evenly", () => {
    const chunker = new Pcm16Chunker(44100);

    const chunks = feed(chunker, 44100, -0.25);

    expect(chunks.length).toBe(20);
    expect(chunks.every((chunk) => chunk.length === 800)).toBe(true);
    expect(chunks[5][400]).toBeCloseTo(-8192, -1);
  });

  it("emits nothing until a whole chunk has arrived, and keeps the rest for the next one", () => {
    const chunker = new Pcm16Chunker(16000);

    expect(chunker.push(new Float32Array(500))).toHaveLength(0);
    expect(chunker.push(new Float32Array(500))).toHaveLength(1); // 1000 samples in, 800 out, 200 kept
    expect(chunker.push(new Float32Array(600))).toHaveLength(1); // 200 + 600 = 800
  });

  it("averages the samples that fall into one output sample", () => {
    const chunker = new Pcm16Chunker(48000);
    const frame = new Float32Array(2400);
    for (let i = 0; i < frame.length; i += 1) {
      frame[i] = i % 3 === 0 ? 0.9 : 0; // a spike every third sample averages to 0.3
    }

    const [chunk] = chunker.push(frame);

    expect(chunk[10]).toBeCloseTo(0.3 * 32767, -1);
  });
});
