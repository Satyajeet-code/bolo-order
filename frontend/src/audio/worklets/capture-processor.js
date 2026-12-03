// Runs on the audio thread: takes the microphone, makes 16 kHz 16-bit PCM chunks and posts them to the page.
import { Pcm16Chunker } from "./pcm-utils.js";

class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // `sampleRate` is a global of the audio worklet scope: the rate of the microphone's context.
    this.chunker = new Pcm16Chunker(sampleRate);
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      for (const chunk of this.chunker.push(channel)) {
        this.port.postMessage(chunk.buffer, [chunk.buffer]);
      }
    }
    return true; // keep running
  }
}

registerProcessor("capture-processor", CaptureProcessor);
