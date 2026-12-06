import { parseServerEvent, type VoiceServerEvent } from "./protocol";

const SOCKET_OPEN = 1; // WebSocket.OPEN

/** The server closed the connection (or never accepted it). `code` is the close code of the server. */
export class VoiceConnectionError extends Error {
  readonly code: number;

  constructor(code: number) {
    super(`The voice connection closed (code ${code})`);
    this.name = "VoiceConnectionError";
    this.code = code;
  }
}

export interface VoiceClientHandlers {
  /** A chunk of the agent's voice: 24 kHz 16-bit mono PCM. */
  onAudio: (audio: ArrayBuffer) => void;
  onEvent: (event: VoiceServerEvent) => void;
  /** The connection closed after it had opened. */
  onClose: (code: number) => void;
}

/** The minimum of a WebSocket that this class uses, so a test can pass a fake. */
export interface SocketLike {
  binaryType: string;
  readyState: number;
  onopen: (() => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code: number }) => void) | null;
  send(data: string | ArrayBuffer): void;
  close(): void;
}

/** One voice call's websocket: audio and JSON messages in both directions. */
export class VoiceClient {
  private socket: SocketLike | null = null;
  private closedByUs = false;
  private muted = false;

  constructor(
    private readonly url: string,
    private readonly handlers: VoiceClientHandlers,
    // A real WebSocket has the members SocketLike lists; its handlers take richer event types, hence the cast.
    private readonly socketFactory: (url: string) => SocketLike = (url) => new WebSocket(url) as unknown as SocketLike,
  ) {}

  /** Opens the connection. Rejects with VoiceConnectionError if it closes before it opened. */
  connect(): Promise<void> {
    return new Promise((resolve, reject) => {
      const socket = this.socketFactory(this.url);
      socket.binaryType = "arraybuffer";
      this.socket = socket;
      let opened = false;

      socket.onopen = () => {
        opened = true;
        resolve();
      };
      socket.onmessage = (message) => this.receive(message.data);
      socket.onclose = (event) => {
        // A close that we asked for is not news: whoever closed already knows what state the call is in.
        if (opened && !this.closedByUs) {
          this.handlers.onClose(event.code);
        } else {
          reject(new VoiceConnectionError(event.code));
        }
      };
    });
  }

  /** Sends a chunk of microphone audio (16 kHz 16-bit mono PCM). Dropped when muted or when the connection is not open. */
  sendAudio(chunk: ArrayBuffer): void {
    if (!this.muted && this.socket?.readyState === SOCKET_OPEN) {
      this.socket.send(chunk);
    }
  }

  /** While muted no microphone audio leaves this page, and the server is told so it drops what is on the way. */
  setMuted(muted: boolean): void {
    this.muted = muted;
    this.sendJson({ type: "mute", muted });
  }

  /**
   * Sends a typed line (a correction: `replaces` is what the agent had heard; or a saved order note).
   * Returns false when the connection is not open, so the line was not sent.
   */
  sendText(text: string, replaces?: string): boolean {
    return this.sendJson({ type: "text", text, replaces });
  }

  /** Tells the server the call is over. */
  end(): void {
    this.sendJson({ type: "end" });
  }

  close(): void {
    this.closedByUs = true;
    this.socket?.close();
  }

  private sendJson(message: object): boolean {
    if (this.socket?.readyState === SOCKET_OPEN) {
      this.socket.send(JSON.stringify(message));
      return true;
    }
    return false;
  }

  private receive(data: unknown): void {
    if (typeof data === "string") {
      const event = parseServerEvent(data);
      if (event) {
        this.handlers.onEvent(event);
      }
    } else if (data instanceof ArrayBuffer) {
      this.handlers.onAudio(data);
    }
  }
}
