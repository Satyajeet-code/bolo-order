import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { AudioCapture } from "../audio/AudioCapture";
import { AudioPlayer } from "../audio/AudioPlayer";
import { loadJournal, saveJournal } from "../offline/offlineData";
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

// The conversation is written to this phone a moment after it last changed, not on every fragment of speech.
const SAVE_DELAY_MS = 400;

/**
 * One voice call: the websocket, the microphone and the speaker, and what the screen needs to show. The conversation
 * is kept on this phone (IndexedDB) as it happens, so a refresh, a crash or a dropped connection does not lose it, and
 * the last one is shown again when the page opens.
 */
export function useVoiceCall(userId: string) {
  const [status, setStatus] = useState<CallStatus>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [agentSpeaking, setAgentSpeaking] = useState(false);
  const [muted, setMuted] = useState(false);
  const [fromLastCall, setFromLastCall] = useState(false);
  const [transcript, dispatch] = useReducer(transcriptReducer, initialTranscript);
  const resources = useRef<CallResources>({});

  useEffect(() => {
    let current = true;
    loadJournal(userId)
      .then((saved) => {
        if (current && saved && saved.turns.length > 0) {
          dispatch({ type: "restore", turns: saved.turns });
          setFromLastCall(true);
        }
      })
      .catch(() => undefined); // no saved conversation (or no IndexedDB): the call works the same
    return () => {
      current = false;
    };
  }, [userId]);

  useEffect(() => {
    if (transcript.turns.length === 0) {
      return;
    }
    const timer = window.setTimeout(() => {
      saveJournal(userId, transcript.turns).catch(() => undefined); // keeping a copy must never break the call
    }, SAVE_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [userId, transcript.turns]);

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
    setFromLastCall(false);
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
            setMessage(closeMessage(code, navigator.onLine));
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

  /**
   * Hands a saved order note to the agent as a typed line. Returns true when it was sent (the caller then removes the
   * note); false when there is no open call, so the note stays saved.
   */
  const sendNote = useCallback((text: string): boolean => {
    const client = resources.current.client;
    if (!client?.sendText(text)) {
      return false;
    }
    resources.current.player?.clear();
    dispatch({ type: "close_turn" });
    dispatch({ type: "typed", text });
    return true;
  }, []);

  /** Ends the call from this side. */
  const stop = useCallback(async () => {
    resources.current.client?.end();
    await teardown();
    setStatus("ended");
  }, [teardown]);

  useEffect(() => () => void teardown(), [teardown]); // leaving the page ends the call

  return {
    status,
    message,
    agentSpeaking,
    muted,
    transcript,
    fromLastCall,
    start,
    stop,
    toggleMute,
    sendCorrection,
    sendNote,
  };
}
