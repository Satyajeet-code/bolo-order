-- 0008: the transcript of each voice session, one row per speaker per turn.
-- Decision: rows are kept and never deleted. Only the owner and admin roles may read them,
-- and the text is not written to log files.

-- Lets chat_history prove that its salesman_id is the salesman who owns the session.
ALTER TABLE voice_sessions ADD CONSTRAINT uq_voice_sessions_id_salesman UNIQUE (id, salesman_id);

CREATE TABLE chat_history (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    session_id     uuid        NOT NULL,
    salesman_id    uuid        NOT NULL,                    -- the salesman of the session, for both speakers
    turn_no        integer     NOT NULL CHECK (turn_no > 0),
    speaker        text        NOT NULL CHECK (speaker IN ('salesman', 'agent')),
    message_text   text        NOT NULL CHECK (length(message_text) > 0),  -- the transcript, assembled from Gemini's fragments
    created_at     timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (session_id, salesman_id) REFERENCES voice_sessions (id, salesman_id) ON DELETE CASCADE,
    -- One row per speaker per turn: a reconnect that replays a turn cannot store it twice.
    CONSTRAINT uq_chat_history_turn UNIQUE (session_id, turn_no, speaker)
);
CREATE INDEX idx_chat_history_salesman ON chat_history (salesman_id, created_at DESC);
CREATE INDEX idx_chat_history_distributor_created ON chat_history (distributor_id, created_at);  -- listing by date
