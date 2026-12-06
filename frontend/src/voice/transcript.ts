import type { Speaker } from "./protocol";

// The conversation as the screen shows it. A turn is what the salesman said and what the agent answered; the
// server closes a turn on "turn_complete" or "interrupted".

export interface Turn {
  id: number;
  salesman: string;
  agent: string;
  /** True when the salesman typed the line (he corrected what the agent heard) instead of saying it. */
  typed?: boolean;
}

export interface TranscriptState {
  turns: Turn[];
  /** True while the last turn can still receive text. */
  open: boolean;
}

export type TranscriptAction =
  | { type: "text"; speaker: Speaker; text: string; final: boolean }
  | { type: "typed"; text: string }
  | { type: "close_turn" }
  /** The conversation of the last call, read back from this phone. Ignored when a conversation is already on screen. */
  | { type: "restore"; turns: Turn[] }
  | { type: "reset" };

export const initialTranscript: TranscriptState = { turns: [], open: false };

// The model sometimes writes its own markers into the text ("<no speech>{pause}") or says nothing but dashes ("---").
// They are not words, so the screen hides them. They are cut from the finished line, not from each fragment, because a
// marker can arrive in pieces and a lone "-" can be the hyphen of "Parle-G".
const MARKERS = /<[^<>]{1,30}>|\{[^{}]{1,30}\}/g;

/** What the screen shows of a line: markers removed, and nothing at all for a line that is only dashes or spaces. */
export function visibleText(line: string): string {
  const text = line.replace(MARKERS, " ").replace(/\s+/g, " ").trim();
  return /^[-–—_.\s]*$/.test(text) ? "" : text;
}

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
    case "typed":
      // A new turn of its own: the line the agent heard stays above it, and the agent's answer goes into this turn.
      return {
        turns: [...state.turns, { id: state.turns.length + 1, salesman: action.text, agent: "", typed: true }],
        open: true,
      };
    case "close_turn":
      return state.open ? { ...state, open: false } : state;
    case "restore":
      return state.turns.length > 0 ? state : { turns: action.turns, open: false };
    case "reset":
      return initialTranscript;
  }
}
