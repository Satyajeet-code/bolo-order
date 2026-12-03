import { pcm16ToFloat32 } from "./worklets/pcm-utils.js";
import playerWorkletUrl from "./worklets/player-processor.js?worker&url";

const OUTPUT_SAMPLE_RATE = 24000; // the model's voice

/** Plays the agent's voice (24 kHz 16-bit mono PCM chunks) and can stop it at once. */
export class AudioPlayer {
  private context: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;

  /**
   * Prepares playback. Must be called from a click, so the browser lets sound play.
   *
   * @param onPlayingChange called with true when sound starts coming out and false when it stops
   */
  async start(onPlayingChange: (playing: boolean) => void): Promise<void> {
    // The context runs at the model's rate, so no resampling is needed on the way out.
    this.context = new AudioContext({ sampleRate: OUTPUT_SAMPLE_RATE });
    await this.context.audioWorklet.addModule(playerWorkletUrl);
    await this.context.resume();

    this.node = new AudioWorkletNode(this.context, "player-processor", { numberOfOutputs: 1, outputChannelCount: [1] });
    this.node.port.onmessage = (event: MessageEvent<{ type: string; playing: boolean }>) => {
      if (event.data.type === "state") {
        onPlayingChange(event.data.playing);
      }
    };
    this.node.connect(this.context.destination);
  }

  /** Queues a chunk of the agent's voice. */
  enqueue(audio: ArrayBuffer): void {
    const usable = audio.byteLength - (audio.byteLength % 2); // whole 16-bit samples only
    const samples = pcm16ToFloat32(new Int16Array(audio, 0, usable / 2));
    this.node?.port.postMessage({ type: "audio", samples }, [samples.buffer]);
  }

  /** Drops everything that is queued: the agent goes silent immediately (the salesman interrupted). */
  clear(): void {
    this.node?.port.postMessage({ type: "clear" });
  }

  /** Safe to call twice. */
  async stop(): Promise<void> {
    this.node?.port.close();
    this.node?.disconnect();
    await this.context?.close().catch(() => undefined);
    this.node = null;
    this.context = null;
  }
}
