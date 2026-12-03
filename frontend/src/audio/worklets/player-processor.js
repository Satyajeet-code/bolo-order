// Runs on the audio thread: plays the agent's audio from a queue, and can drop the queue at once ("clear"),
// which is how the agent goes silent the moment the salesman interrupts.

class PlayerProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.queue = []; // Float32Array chunks waiting to be played
    this.offset = 0; // how much of the first chunk was already played
    this.playing = false;
    this.port.onmessage = (event) => {
      const message = event.data;
      if (message.type === "audio") {
        this.queue.push(message.samples);
      } else if (message.type === "clear") {
        this.queue = [];
        this.offset = 0;
      }
    };
  }

  process(inputs, outputs) {
    const output = outputs[0][0];
    let written = 0;
    while (written < output.length && this.queue.length > 0) {
      const head = this.queue[0];
      const count = Math.min(output.length - written, head.length - this.offset);
      output.set(head.subarray(this.offset, this.offset + count), written);
      written += count;
      this.offset += count;
      if (this.offset >= head.length) {
        this.queue.shift();
        this.offset = 0;
      }
    }
    output.fill(0, written);

    const playing = written > 0;
    if (playing !== this.playing) {
      this.playing = playing;
      this.port.postMessage({ type: "state", playing });
    }
    return true;
  }
}

registerProcessor("player-processor", PlayerProcessor);
