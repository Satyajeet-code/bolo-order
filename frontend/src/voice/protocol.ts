// The messages of the /ws/voice websocket. They mirror backend/schemas/voice.py.

export type Speaker = "salesman" | "agent";

export interface VoiceServerEvent {
  type: "transcript" | "interrupted" | "turn_complete" | "error";
  speaker?: Speaker;
  // For a transcript: a fragment to append to this speaker's line (final false), or, when final is true, the whole
  // line of this turn, which replaces what was appended.
  text?: string;
  final?: boolean;
  message?: string;
}

const EVENT_TYPES = ["transcript", "interrupted", "turn_complete", "error"];

/** Reads a text frame from the server. Returns null for anything that is not a known event. */
export function parseServerEvent(raw: string): VoiceServerEvent | null {
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value === "object" && value !== null && EVENT_TYPES.includes((value as { type?: string }).type ?? "")) {
      return value as VoiceServerEvent;
    }
  } catch {
    // not JSON: ignored below
  }
  return null;
}

/** The websocket address on the same host as the page (wss on https), so it also works behind the dev proxy. */
export function buildVoiceUrl(location: { protocol: string; host: string }): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/ws/voice`;
}

const NORMAL_CLOSE_CODES = [1000, 1001, 1005];

/** True when the server closed the call in the ordinary way. */
export function isNormalClose(code: number): boolean {
  return NORMAL_CLOSE_CODES.includes(code);
}

/**
 * A sentence for the person using the app, for each close code the server uses (see routes/voice_routes.py). When the
 * phone has no internet the cause is that, whatever code the browser reports for a dropped connection.
 */
export function closeMessage(code: number, online = true): string {
  if (!online && code !== 4401 && code !== 4403 && code !== 1011) {
    return "The internet connection was lost. What was said is saved on this phone. Start the call again when you are back online.";
  }
  switch (code) {
    case 4401:
      return "You are not logged in any more. Log in again.";
    case 4403:
      return "This account cannot start a call.";
    case 1011:
      return "The voice service is not available right now. Check the server settings.";
    default:
      return "The connection was closed.";
  }
}
