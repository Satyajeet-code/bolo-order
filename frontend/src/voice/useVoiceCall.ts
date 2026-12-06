import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { AudioCapture } from "../audio/AudioCapture";
import { AudioPlayer } from "../audio/AudioPlayer";
import { buildVoiceUrl, closeMessage, isNormalClose, type VoiceServerEvent } from "./protocol";
import { initialTranscript, transcriptReducer } from "./transcript";
import { VoiceClient, VoiceConnectionError } from "./VoiceClient";

export type CallStatus = "idle" | "connecting" | "live" | "ended" | "error";

// The player reports "stopped" between two chunks of speech; wait a little before saying the agent is silent.
const SPEAKING_HOLD_MS = 300;

interface CallResources {
  client?: VoiceClient;
  capture?: AudioCapture;
  player?: AudioPlayer;
  speakingTimer?: number;
}

/** A sentence for the person using the app, for whatever went wrong while the call started. */
function describeStartError(error: unknown): string {
  if (error instanceof VoiceConnectionError) {
    return closeMessage(error.code);
  }
  if (error instanceof DOMException && error.name === "NotAllowedError") {
    return "The microphone is blocked. Allow it in the browser and try again.";
  }
  if (error instanceof DOMException && error.name === "NotFoundError") {
    return "No microphone was found on this device.";
  }
  return "The call could not be started.";
}

/** One voice call: the websocket, the microphone and the speaker, and what the screen needs to show. */
export function useVoiceCall() {
  const [status, setStatus] = useState<CallStatus>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [agentSpeaking, setAgentSpeaking] = useState(false);
  const [muted, setMuted] = useState(false);
  const [transcript, dispatch] = useReducer(transcriptReducer, initialTranscript);
  const resources = useRef<CallResources>({});

  /** Stops the microphone, the speaker and the connection. Safe to call twice. */
  const teardown = useCallback(async () => {
    const { client, capture, player, speakingTimer } = resources.current;
    resources.current = {};
    window.clearTimeout(speakingTimer);
    setAgentSpeaking(false);
    setMuted(false); // the next call starts with the microphone on
    client?.close();
    await Promise.all([capture?.stop(), player?.stop()]);
  }, []);

  const handleEvent = useCallback((event: VoiceServerEvent) => {
    switch (event.type) {
      case "transcript":
        if (event.speaker && event.text) {
          dispatch({ type: "text", speaker: event.speaker, text: event.text, final: event.final === true });
        }
        break;
      case "interrupted":
        resources.current.player?.clear(); // the agent goes silent at once
        dispatch({ type: "close_turn" });
        break;
      case "turn_complete":
        dispatch({ type: "close_turn" });
        break;
      case "error":
        setMessage(event.message ?? "The voice service reported an error.");
        break;
      default:
        break;
    }
  }, []);

  /** Starts a call. Call it from a click: the browser allows audio only after one. */
  const start = useCallback(async () => {
    setMessage(null);
    setStatus("connecting");
    dispatch({ type: "reset" });

    const player = new AudioPlayer();
    const capture = new AudioCapture();
    resources.current = { player, capture };

    try {
      await player.start((playing) => {
        window.clearTimeout(resources.current.speakingTimer);
        if (playing) {
          setAgentSpeaking(true);
        } else {
          resources.current.speakingTimer = window.setTimeout(() => setAgentSpeaking(false), SPEAKING_HOLD_MS);
        }
      });

      const client = new VoiceClient(buildVoiceUrl(window.location), {
        onAudio: (audio) => player.enqueue(audio),
        onEvent: handleEvent,
        onClose: (code) => {
          void teardown();
          if (isNormalClose(code)) {
            setStatus("ended");
          } else {
            setStatus("error");
            setMessage(closeMessage(code));
          }
        },
      });
      resources.current.client = client;

      await client.connect();
      await capture.start((chunk) => client.sendAudio(chunk));
      setStatus("live");
    } catch (error) {
      await teardown();
      setStatus("error");
      setMessage(describeStartError(error));
    }
  }, [handleEvent, teardown]);

  /** Mutes or unmutes the microphone: while muted the model hears nothing. The agent's voice is not affected. */
  const toggleMute = useCallback(() => {
    const client = resources.current.client;
    if (!client) {
      return;
    }
    const next = !muted;
    client.setMuted(next);
    setMuted(next);
  }, [muted]);

  /** Sends a line the salesman corrected by typing. It becomes a turn of its own, and the agent stops talking. */
  const sendCorrection = useCallback((text: string, heard: string) => {
    const line = text.trim();
    const client = resources.current.client;
    if (!line || !client) {
      return;
    }
    resources.current.player?.clear(); // what the agent was saying is about the misheard line
    dispatch({ type: "close_turn" });
    dispatch({ type: "typed", text: line });
    client.sendText(line, heard);
  }, []);

  /** Ends the call from this side. */
  const stop = useCallback(async () => {
    resources.current.client?.end();
    await teardown();
    setStatus("ended");
  }, [teardown]);

  useEffect(() => () => void teardown(), [teardown]); // leaving the page ends the call

  return { status, message, agentSpeaking, muted, transcript, start, stop, toggleMute, sendCorrection };
}
