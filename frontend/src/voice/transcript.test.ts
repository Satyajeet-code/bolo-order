import { describe, expect, it } from "vitest";

import { initialTranscript, transcriptReducer, type TranscriptState, visibleText } from "./transcript";

function apply(state: TranscriptState, ...actions: Parameters<typeof transcriptReducer>[1][]) {
  return actions.reduce(transcriptReducer, state);
}

describe("transcriptReducer", () => {
  it("restores the conversation kept on the phone, closed, so a new call never appends to it", () => {
    const saved = [{ id: 1, salesman: "sharma store", agent: "Sharma General Store, sahi?" }];

    const restored = apply(initialTranscript, { type: "restore", turns: saved });

    expect(restored).toEqual({ turns: saved, open: false });
    const next = apply(restored, { type: "text", speaker: "salesman", text: "haan", final: false });
    expect(next.turns).toHaveLength(2);
  });

  it("does not replace a conversation that is already on screen with an older saved one", () => {
    const live = apply(initialTranscript, { type: "text", speaker: "salesman", text: "hello", final: false });

    const after = apply(live, { type: "restore", turns: [{ id: 1, salesman: "old", agent: "" }] });

    expect(after).toBe(live);
  });

  it("appends fragments, and the final text replaces what was appended", () => {
    const fragments = apply(
      initialTranscript,
      { type: "text", speaker: "salesman", text: "do packet ", final: false },
      { type: "text", speaker: "salesman", text: "Surf Excel", final: false },
    );
    expect(fragments.turns).toEqual([{ id: 1, salesman: "do packet Surf Excel", agent: "" }]);

    const finished = apply(fragments, { type: "text", speaker: "salesman", text: "Do packet Surf Excel.", final: true });
    expect(finished.turns).toEqual([{ id: 1, salesman: "Do packet Surf Excel.", agent: "" }]);
  });

  it("shows a final text that arrives alone (Gemini 3.x sends no fragments)", () => {
    const state = apply(initialTranscript, { type: "text", speaker: "salesman", text: "do packet", final: true });

    expect(state.turns).toEqual([{ id: 1, salesman: "do packet", agent: "" }]);
  });

  it("keeps both speakers in the same turn until it is closed, then starts a new one", () => {
    const state = apply(
      initialTranscript,
      { type: "text", speaker: "salesman", text: "do packet", final: true },
      { type: "text", speaker: "agent", text: "Theek hai", final: true },
      { type: "close_turn" },
      { type: "text", speaker: "salesman", text: "aur kuch", final: true },
    );

    expect(state.turns).toEqual([
      { id: 1, salesman: "do packet", agent: "Theek hai" },
      { id: 2, salesman: "aur kuch", agent: "" },
    ]);
    expect(state.open).toBe(true);
  });

  it("keeps the text as it came: the screen cleans it, so a hyphen or a split marker is never lost", () => {
    const state = apply(
      initialTranscript,
      { type: "text", speaker: "agent", text: "Parle", final: false },
      { type: "text", speaker: "agent", text: "-", final: false },
      { type: "text", speaker: "agent", text: "G", final: false },
    );

    expect(state.turns[0].agent).toBe("Parle-G");
  });

  it("keeps the line the agent heard and adds the typed correction as a new turn that takes the agent's answer", () => {
    const state = apply(
      initialTranscript,
      { type: "text", speaker: "salesman", text: "Marle ji 1 carton", final: true },
      { type: "text", speaker: "agent", text: "Yeh nahi mila", final: true },
      { type: "typed", text: "Parle-G 1 carton" },
      { type: "text", speaker: "agent", text: "Parle-G Carton, 1.", final: true },
    );

    expect(state.turns).toEqual([
      { id: 1, salesman: "Marle ji 1 carton", agent: "Yeh nahi mila" },
      { id: 2, salesman: "Parle-G 1 carton", agent: "Parle-G Carton, 1.", typed: true },
    ]);
  });

  it("closing with nothing open changes nothing, and reset clears everything", () => {
    expect(transcriptReducer(initialTranscript, { type: "close_turn" })).toBe(initialTranscript);
    const state = apply(initialTranscript, { type: "text", speaker: "agent", text: "Hello", final: true }, { type: "reset" });
    expect(state).toEqual(initialTranscript);
  });
});

describe("visibleText", () => {
  it("shows nothing for the model's own markers", () => {
    expect(visibleText("<no speech>{pause}")).toBe("");
    expect(visibleText("<no speech>")).toBe("");
    expect(visibleText("{pause}")).toBe("");
  });

  it("shows nothing for a line of only dashes or spaces", () => {
    expect(visibleText("---")).toBe("");
    expect(visibleText(" - – — ")).toBe("");
    expect(visibleText("")).toBe("");
  });

  it("cuts a marker out of a real sentence and keeps the words", () => {
    expect(visibleText("Theek hai {pause} agla item bataiye")).toBe("Theek hai agla item bataiye");
    expect(visibleText("<no speech>Order place ho gaya.")).toBe("Order place ho gaya.");
  });

  it("finds a marker that arrived in pieces, because the whole line is cleaned", () => {
    const line = ["<no ", "speech>", "{pau", "se}"].join("");

    expect(visibleText(line)).toBe("");
  });

  it("leaves real text alone: hyphens in names, numbers, prices and Devanagari", () => {
    expect(visibleText("Parle-G Carton 10 packet")).toBe("Parle-G Carton 10 packet");
    expect(visibleText("Total 1080 rupaye. Sab theek hai?")).toBe("Total 1080 rupaye. Sab theek hai?");
    expect(visibleText("शर्मा जी के दुकान के लिए")).toBe("शर्मा जी के दुकान के लिए");
  });
});
