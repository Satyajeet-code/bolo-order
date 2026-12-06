import { describe, expect, it, vi } from "vitest";

import type { VoiceServerEvent } from "./protocol";
import { type SocketLike, VoiceClient, VoiceConnectionError } from "./VoiceClient";

class FakeSocket implements SocketLike {
  binaryType = "blob";
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  sent: Array<string | ArrayBuffer> = [];

  send(data: string | ArrayBuffer) {
    this.sent.push(data);
  }

  close() {
    this.readyState = 3;
    this.onclose?.({ code: 1000 });
  }

  open() {
    this.readyState = 1;
    this.onopen?.();
  }
}

function setup() {
  const socket = new FakeSocket();
  const handlers = { onAudio: vi.fn(), onEvent: vi.fn(), onClose: vi.fn() };
  const client = new VoiceClient("ws://test", handlers, () => socket);
  return { socket, handlers, client };
}

async function openClient() {
  const setupResult = setup();
  const connecting = setupResult.client.connect();
  setupResult.socket.open();
  await connecting;
  return setupResult;
}

describe("VoiceClient mute and typed lines", () => {
  it("sends no microphone audio while muted, and tells the server", async () => {
    const { socket, client } = await openClient();
    const chunk = new ArrayBuffer(4);

    client.sendAudio(chunk);
    client.setMuted(true);
    client.sendAudio(chunk);
    client.setMuted(false);
    client.sendAudio(chunk);

    expect(socket.sent).toEqual([
      chunk,
      JSON.stringify({ type: "mute", muted: true }),
      JSON.stringify({ type: "mute", muted: false }),
      chunk,
    ]);
  });

  it("sends a corrected line with what the agent had heard", async () => {
    const { socket, client } = await openClient();

    client.sendText("Parle-G 1 carton", "Marle ji 1 carton");

    expect(socket.sent).toEqual([
      JSON.stringify({ type: "text", text: "Parle-G 1 carton", replaces: "Marle ji 1 carton" }),
    ]);
  });

  it("says whether a typed line was sent, so a saved note is removed only after it went", async () => {
    const { socket, client } = await openClient();

    expect(client.sendText("sharma store 2 carton parle")).toBe(true);

    socket.readyState = 3; // the connection dropped
    expect(client.sendText("verma traders 5 surf")).toBe(false);
    expect(socket.sent).toHaveLength(1);
  });
});

describe("VoiceClient", () => {
  it("connects when the socket opens and asks for binary frames as ArrayBuffer", async () => {
    const { socket, client } = setup();

    const connecting = client.connect();
    socket.open();
    await connecting;

    expect(socket.binaryType).toBe("arraybuffer");
  });

  it("rejects with the close code when the server closes before the socket opened", async () => {
    const { socket, handlers, client } = setup();

    const connecting = client.connect();
    socket.onclose?.({ code: 4401 });

    await expect(connecting).rejects.toMatchObject({ code: 4401 });
    await expect(connecting).rejects.toBeInstanceOf(VoiceConnectionError);
    expect(handlers.onClose).not.toHaveBeenCalled();
  });

  it("tells the handler when an open connection closes", async () => {
    const { socket, handlers, client } = setup();
    const connecting = client.connect();
    socket.open();
    await connecting;

    socket.onclose?.({ code: 1011 });

    expect(handlers.onClose).toHaveBeenCalledWith(1011);
  });

  it("sends binary frames to onAudio and known JSON frames to onEvent, and ignores the rest", async () => {
    const { socket, handlers, client } = setup();
    const connecting = client.connect();
    socket.open();
    await connecting;

    const audio = new Uint8Array([1, 2, 3, 4]).buffer;
    socket.onmessage?.({ data: audio });
    socket.onmessage?.({ data: '{"type":"turn_complete"}' });
    socket.onmessage?.({ data: "garbage" });
    socket.onmessage?.({ data: new Blob(["x"]) });

    expect(handlers.onAudio).toHaveBeenCalledExactlyOnceWith(audio);
    expect(handlers.onEvent).toHaveBeenCalledExactlyOnceWith({ type: "turn_complete" } satisfies VoiceServerEvent);
  });

  it("sends audio and the end message only while the socket is open", async () => {
    const { socket, client } = setup();
    client.sendAudio(new ArrayBuffer(4)); // before connect: dropped
    const connecting = client.connect();
    client.sendAudio(new ArrayBuffer(4)); // connecting: dropped
    socket.open();
    await connecting;

    const chunk = new ArrayBuffer(8);
    client.sendAudio(chunk);
    client.end();

    expect(socket.sent).toEqual([chunk, '{"type":"end"}']);

    socket.readyState = 3;
    client.sendAudio(chunk);
    expect(socket.sent).toHaveLength(2);
  });

  it("does not report a close that the client itself asked for", async () => {
    const { socket, client, handlers } = setup();
    const connecting = client.connect();
    socket.open();
    await connecting;

    client.close(); // the fake socket answers with onclose, like a real one

    expect(handlers.onClose).not.toHaveBeenCalled();
  });
});
