-- 0009: how fast the agent starts to answer. One row per turn of a voice call in which the salesman spoke and the agent
-- answered with sound: the milliseconds from the end of his speech to the first agent audio (the "time to first token"
-- of a model that speaks; there is no text token). The owner's dashboard shows the median (p50) and p95.
--
-- The end of his speech is measured on the server, so it is an estimate. `anchor` says how it was found:
--   'activity_end'  Gemini's own end-of-speech signal (the most exact one)
--   'transcript'    the arrival of the last fragment of the transcript of what he said (it can lag)
-- `late_transcript` is true when more of his transcript arrived after the agent had started to speak: the number is
-- then too low, so statistics leave those turns out. `had_tools` is true when the agent called tools before it spoke:
-- that turn includes the time of the tools.
-- Only ids, numbers and these flags are kept: never what was said.

CREATE TABLE voice_turns (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id  uuid        NOT NULL REFERENCES distributors (id),
    salesman_id     uuid        NOT NULL REFERENCES users (id),
    session_id      uuid        NOT NULL,  -- the voice call
    ttft_ms         integer     NOT NULL CHECK (ttft_ms >= 0),
    anchor          text        NOT NULL CHECK (anchor IN ('activity_end', 'transcript')),
    had_tools       boolean     NOT NULL,
    late_transcript boolean     NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()  -- when the turn ended
);

-- The dashboard reads a distribution's recent turns.
CREATE INDEX idx_voice_turns_distributor_recent ON voice_turns (distributor_id, created_at DESC);
