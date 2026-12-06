import { type FormEvent, useState } from "react";

interface Props {
  /** What the agent heard, as the screen shows it. */
  text: string;
  /** True while the call is live: a line can be corrected only while the agent can still hear the correction. */
  canEdit: boolean;
  /** Called with what he typed. */
  onSend: (text: string) => void;
}

/** A correction is worth sending when it says something, and something other than what was already heard. */
export function canSendCorrection(draft: string, heard: string): boolean {
  const typed = draft.trim();
  return typed !== "" && typed !== heard.trim();
}

/** A line the salesman said, with a button to fix it by typing when the noise made the agent hear it wrong. */
export function HeardLine({ text, canEdit, onSend }: Props) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(text);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (canSendCorrection(draft, text)) {
      onSend(draft.trim());
      setEditing(false);
    }
  }

  if (editing && canEdit) {
    return (
      <form className="line line-you edit-form" onSubmit={submit}>
        <label>
          <strong>Correct what you said</strong>
          <input
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={500}
            autoFocus
            onKeyDown={(event) => event.key === "Escape" && setEditing(false)}
          />
        </label>
        <span className="button-row">
          <button type="submit" className="primary-button" disabled={!canSendCorrection(draft, text)}>
            Send
          </button>
          <button type="button" className="link-button" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </span>
      </form>
    );
  }

  return (
    <p className="line line-you">
      <strong>You</strong> {text}
      {canEdit && (
        <button
          type="button"
          className="link-button"
          onClick={() => {
            setDraft(text);
            setEditing(true);
          }}
          aria-label={`Edit: ${text}`}
        >
          Edit
        </button>
      )}
    </p>
  );
}
