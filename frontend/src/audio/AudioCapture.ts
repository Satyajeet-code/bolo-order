// Vite bundles the worklet with the files it imports and gives back its address.
import captureWorkletUrl from "./worklets/capture-processor.js?worker&url";

/** The microphone: turns it into 16 kHz 16-bit mono PCM chunks of 50 ms (the worklet does the conversion). */
export class AudioCapture {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;

  /**
   * Asks for the microphone and starts delivering chunks. Must be called from a click (browsers refuse audio
   * otherwise). Rejects with a DOMException named NotAllowedError when the person says no.
   */
  async start(onChunk: (chunk: ArrayBuffer) => void): Promise<void> {
    // Echo cancellation matters: the agent's voice comes out of the same phone that listens.
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });

    // The context keeps the device's own rate; the worklet converts to 16 kHz itself (the same in every browser).
    this.context = new AudioContext();
    await this.context.audioWorklet.addModule(captureWorkletUrl);

    const source = this.context.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.context, "capture-processor", {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      channelCount: 1,
    });
    this.node.port.onmessage = (event: MessageEvent<ArrayBuffer>) => onChunk(event.data);

    // A node only runs when it is connected to the output; a gain of 0 keeps the microphone out of the speakers.
    const silent = this.context.createGain();
    silent.gain.value = 0;
    source.connect(this.node);
    this.node.connect(silent);
    silent.connect(this.context.destination);
  }

  /** Releases the microphone. Safe to call twice. */
  async stop(): Promise<void> {
    this.node?.port.close();
    this.node?.disconnect();
    this.stream?.getTracks().forEach((track) => track.stop());
    await this.context?.close().catch(() => undefined);
    this.node = null;
    this.stream = null;
    this.context = null;
  }
}
