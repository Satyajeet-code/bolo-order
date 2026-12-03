import { useEffect, useRef } from "react";

import type { User } from "../api/ApiClient";
import { type CallStatus, useVoiceCall } from "../voice/useVoiceCall";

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
  const { status, message, agentSpeaking, transcript, start, stop } = useVoiceCall();
  const bottom = useRef<HTMLDivElement>(null);
  const inCall = status === "connecting" || status === "live";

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
          {agentSpeaking ? "Bolo is speaking" : STATUS_TEXT[status]}
        </span>
      </header>

      <section className="card">
        <button
          type="button"
          className={`call-button ${inCall ? "call-button-live" : ""}`}
          onClick={() => void (inCall ? stop() : start())}
          disabled={status === "connecting"}
          aria-label={inCall ? "End call" : "Start call"}
        >
          {inCall ? "End call" : "Start call"}
        </button>
        {message && (
          <p className="error" role="alert">
            {message}
          </p>
        )}
      </section>

      <section className="transcript" aria-live="polite" aria-label="Conversation">
        {transcript.turns.length === 0 && (
          <p className="empty">{inCall ? "Say something to begin." : "The conversation will appear here."}</p>
        )}
        {transcript.turns.map((turn) => (
          <article key={turn.id} className="turn">
            {turn.salesman && (
              <p className="line line-you">
                <strong>You</strong> {turn.salesman}
              </p>
            )}
            {turn.agent && (
              <p className="line line-bolo">
                <strong>Bolo</strong> {turn.agent}
              </p>
            )}
          </article>
        ))}
        <div ref={bottom} />
      </section>

      <button type="button" className="link-button" onClick={onLogout} disabled={inCall}>
        Log out
      </button>
    </main>
  );
}
