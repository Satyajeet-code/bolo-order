import type { Speaker } from "./protocol";

// The conversation as the screen shows it. A turn is what the salesman said and what the agent answered; the
// server closes a turn on "turn_complete" or "interrupted".

export interface Turn {
  id: number;
  salesman: string;
  agent: string;
}

export interface TranscriptState {
  turns: Turn[];
  /** True while the last turn can still receive text. */
  open: boolean;
}

export type TranscriptAction =
  | { type: "text"; speaker: Speaker; text: string; final: boolean }
  | { type: "close_turn" }
  | { type: "reset" };

export const initialTranscript: TranscriptState = { turns: [], open: false };

export function transcriptReducer(state: TranscriptState, action: TranscriptAction): TranscriptState {
  switch (action.type) {
    case "text": {
      const turns = state.open ? [...state.turns] : [...state.turns, { id: state.turns.length + 1, salesman: "", agent: "" }];
      const current = { ...turns[turns.length - 1] };
      // A fragment is appended; the final text of the turn is the whole line and replaces what was appended.
      current[action.speaker] = action.final ? action.text : current[action.speaker] + action.text;
      turns[turns.length - 1] = current;
      return { turns, open: true };
    }
    case "close_turn":
      return state.open ? { ...state, open: false } : state;
    case "reset":
      return initialTranscript;
  }
}
