import { describe, expect, it } from "vitest";

import { initialTranscript, transcriptReducer, type TranscriptState } from "./transcript";

function apply(state: TranscriptState, ...actions: Parameters<typeof transcriptReducer>[1][]) {
  return actions.reduce(transcriptReducer, state);
}

describe("transcriptReducer", () => {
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

  it("closing with nothing open changes nothing, and reset clears everything", () => {
    expect(transcriptReducer(initialTranscript, { type: "close_turn" })).toBe(initialTranscript);
    const state = apply(initialTranscript, { type: "text", speaker: "agent", text: "Hello", final: true }, { type: "reset" });
    expect(state).toEqual(initialTranscript);
  });
});
