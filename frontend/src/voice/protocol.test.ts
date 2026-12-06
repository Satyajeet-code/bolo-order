import { describe, expect, it } from "vitest";

import { buildVoiceUrl, closeMessage, isNormalClose, parseServerEvent } from "./protocol";

describe("parseServerEvent", () => {
  it("reads a known event", () => {
    expect(parseServerEvent('{"type":"transcript","speaker":"agent","text":"Theek hai","final":false}')).toEqual({
      type: "transcript",
      speaker: "agent",
      text: "Theek hai",
      final: false,
    });
  });

  it("ignores anything that is not a known event", () => {
    expect(parseServerEvent("not json")).toBeNull();
    expect(parseServerEvent('{"type":"surprise"}')).toBeNull();
    expect(parseServerEvent("[]")).toBeNull();
    expect(parseServerEvent("null")).toBeNull();
  });
});

describe("buildVoiceUrl", () => {
  it("uses ws on http and wss on https, on the page's own host", () => {
    expect(buildVoiceUrl({ protocol: "http:", host: "localhost:5173" })).toBe("ws://localhost:5173/ws/voice");
    expect(buildVoiceUrl({ protocol: "https:", host: "bolo.example" })).toBe("wss://bolo.example/ws/voice");
  });
});

describe("close codes", () => {
  it("treats 1000, 1001 and 1005 as a normal end", () => {
    expect([1000, 1001, 1005].every(isNormalClose)).toBe(true);
    expect(isNormalClose(1011)).toBe(false);
  });

  it("has a sentence for the codes the server uses", () => {
    expect(closeMessage(4401)).toContain("Log in");
    expect(closeMessage(4403)).toContain("cannot start a call");
    expect(closeMessage(1011)).toContain("not available");
    expect(closeMessage(4999)).toBe("The connection was closed.");
  });

  it("blames the internet when the phone has none, and tells the person the conversation is saved", () => {
    expect(closeMessage(1006, false)).toContain("internet connection was lost");
    expect(closeMessage(1006, false)).toContain("saved on this phone");
  });

  it("still says the real reason when the server closed the call on purpose, online or not", () => {
    expect(closeMessage(4401, false)).toContain("Log in");
    expect(closeMessage(4403, false)).toContain("cannot start a call");
    expect(closeMessage(1011, false)).toContain("not available");
  });
});
