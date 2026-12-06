import { type SubmitEvent, useState } from "react";

import { MAX_NOTE_CHARS } from "../offline/offlineData";
import { useOrderNotes } from "../offline/useOrderNotes";

interface Props {
  userId: string;
  /** True while a call is live: only then can a note be handed to the agent. */
  canSend: boolean;
  /** Hands the note to the agent. Returns true when it was sent. */
  onSend: (text: string) => boolean;
}

/**
 * Order notes: a line typed on the phone and kept in IndexedDB. It works with no network at all. When a call is live,
 * "Send to Bolo" hands the note to the agent as a typed line (Bolo still reads the order back and asks for the OK,
 * like for any order). A note is removed only after it was sent, so a dropped connection never loses it.
 */
export function OrderNotes({ userId, canSend, onSend }: Props) {
  const { notes, error, add, remove } = useOrderNotes(userId);
  const [text, setText] = useState("");

  async function save(event: SubmitEvent) {
    event.preventDefault();
    if (await add(text)) {
      setText("");
    }
  }

  async function send(id: string, noteText: string) {
    if (onSend(noteText)) {
      await remove(id);
    }
  }

  return (
    <section className="card" aria-labelledby="notes-heading">
      <h2 id="notes-heading">Order notes</h2>
      <p className="hint">
        No network? Type the order here. It is saved on this phone, and you can send it to Bolo once a call is live.
      </p>
      <form className="edit-form" onSubmit={(event) => void save(event)}>
        <label className="field">
          <span>Shop and items</span>
          <input
            value={text}
            onChange={(event) => setText(event.target.value)}
            maxLength={MAX_NOTE_CHARS}
            placeholder="Sharma General Store, 2 carton Parle-G"
          />
        </label>
        <button type="submit" className="primary-button" disabled={text.trim() === ""}>
          Save note
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notes.length > 0 && (
        <ul className="people">
          {notes.map((note) => (
            <li key={note.id}>
              <span>{note.text}</span>
              <span className="button-row">
                <button
                  type="button"
                  className="link-button"
                  onClick={() => void send(note.id, note.text)}
                  disabled={!canSend}
                  title={canSend ? undefined : "Start a call first"}
                >
                  Send to Bolo
                </button>
                <button type="button" className="link-button" onClick={() => void remove(note.id)}>
                  Delete
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
