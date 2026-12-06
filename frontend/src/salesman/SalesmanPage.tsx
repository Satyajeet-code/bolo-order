import { useEffect, useRef } from "react";

import type { User } from "../api/ApiClient";
import { useOnline } from "../offline/useOnline";
import { visibleText } from "../voice/transcript";
import { type CallStatus, useVoiceCall } from "../voice/useVoiceCall";
import { HeardLine } from "./HeardLine";
import { OrderNotes } from "./OrderNotes";

const STATUS_TEXT: Record<CallStatus, string> = {
  idle: "Ready",
  connecting: "Connecting…",
  live: "Listening",
  ended: "Call ended",
  error: "Problem",
};

interface Props {
  user: User;
  onLogout: () => void;
}

/** The salesman's screen: one button to start and end the call, and the conversation as it happens. */
export function SalesmanPage({ user, onLogout }: Props) {
  const { status, message, agentSpeaking, muted, transcript, fromLastCall, start, stop, toggleMute, sendCorrection, sendNote } =
    useVoiceCall(user.id);
  const online = useOnline();
  const bottom = useRef<HTMLDivElement>(null);
  const inCall = status === "connecting" || status === "live";
  const live = status === "live";

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [transcript.turns]);

  return (
    <main className="page">
      <header className="header">
        <div>
          <h1>{user.distributor_name}</h1>
          <p className="hint">{user.email}</p>
        </div>
        <span className={`chip chip-${status}`} role="status">
          {live && muted ? "Muted: Bolo cannot hear you" : agentSpeaking ? "Bolo is speaking" : STATUS_TEXT[status]}
        </span>
      </header>

      <section className="card">
        <button
          type="button"
          className={`call-button ${inCall ? "call-button-live" : ""}`}
          onClick={() => void (inCall ? stop() : start())}
          disabled={status === "connecting" || (!inCall && !online)}
          aria-label={inCall ? "End call" : "Start call"}
        >
          {inCall ? "End call" : "Start call"}
        </button>
        {!online && (
          <p className="notice" role="status">
            No internet. You can still save an order note below; start a call when you are back online.
          </p>
        )}
        {live && (
          <button
            type="button"
            className={`mute-button ${muted ? "mute-button-on" : ""}`}
            onClick={toggleMute}
            aria-pressed={muted}
          >
            {muted ? "Unmute microphone" : "Mute microphone"}
          </button>
        )}
        {message && (
          <p className="error" role="alert">
            {message}
          </p>
        )}
      </section>

      <OrderNotes userId={user.id} canSend={live} onSend={sendNote} />

      <section className="transcript" aria-live="polite" aria-label="Conversation">
        {fromLastCall && <p className="hint">From your last call, kept on this phone.</p>}
        {transcript.turns.length === 0 && (
          <p className="empty">{inCall ? "Say something to begin." : "The conversation will appear here."}</p>
        )}
        {transcript.turns.map((turn) => {
          const salesman = visibleText(turn.salesman);
          const agent = visibleText(turn.agent);
          if (!salesman && !agent) {
            return null; // a turn that held only markers or dashes
          }
          return (
            <article key={turn.id} className="turn">
              {salesman &&
                (turn.typed ? (
                  <p className="line line-you">
                    <strong>You (typed)</strong> {salesman}
                  </p>
                ) : (
                  <HeardLine text={salesman} canEdit={live} onSend={(text) => sendCorrection(text, salesman)} />
                ))}
              {agent && (
                <p className="line line-bolo">
                  <strong>Bolo</strong> {agent}
                </p>
              )}
            </article>
          );
        })}
        <div ref={bottom} />
      </section>

      <button type="button" className="link-button" onClick={onLogout} disabled={inCall}>
        Log out
      </button>
    </main>
  );
}
