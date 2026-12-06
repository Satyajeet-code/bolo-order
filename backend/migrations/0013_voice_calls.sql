-- 0013: what each voice call used and how long it lasted. One row per call, written when the call ends. It is the basis of
-- the cost math on the owner's dashboard: Gemini tokens x Google's price = cost, divided by the orders posted in the
-- call(s) = cost per order; the call's length per order = how long the capture of an order really took.
--
-- The tokens are the sum, over the turns of the call, of the usage that Gemini Live reported at the end of each turn
-- (the Live API bills the whole conversation again every turn, so the sum is what is billed). Prices are NOT stored: the
-- cost is worked out when it is read, so a change of price needs no migration.
--
-- *_other_tokens are tokens Gemini counted but did not give a kind to (the details do not always add up to the total);
-- they are priced at the audio rate, the higher one. Only ids, counts and milliseconds are kept: never what was said.

CREATE TABLE voice_calls (
    session_id             uuid PRIMARY KEY,  -- the call (the session_id of VoiceSessionService, also on its orders)
    distributor_id         uuid        NOT NULL REFERENCES distributors (id),
    salesman_id            uuid        NOT NULL REFERENCES users (id),
    started_at             timestamptz NOT NULL,
    duration_ms            integer     NOT NULL CHECK (duration_ms >= 0),
    turns                  integer     NOT NULL CHECK (turns >= 0),
    turns_with_usage       integer     NOT NULL CHECK (turns_with_usage >= 0),  -- turns for which Gemini reported usage
    prompt_text_tokens     integer     NOT NULL DEFAULT 0 CHECK (prompt_text_tokens >= 0),
    prompt_audio_tokens    integer     NOT NULL DEFAULT 0 CHECK (prompt_audio_tokens >= 0),
    prompt_other_tokens    integer     NOT NULL DEFAULT 0 CHECK (prompt_other_tokens >= 0),
    response_text_tokens   integer     NOT NULL DEFAULT 0 CHECK (response_text_tokens >= 0),
    response_audio_tokens  integer     NOT NULL DEFAULT 0 CHECK (response_audio_tokens >= 0),
    response_other_tokens  integer     NOT NULL DEFAULT 0 CHECK (response_other_tokens >= 0),
    thoughts_tokens        integer     NOT NULL DEFAULT 0 CHECK (thoughts_tokens >= 0),  -- billed at the text output rate
    created_at             timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_voice_calls_recent ON voice_calls (distributor_id, started_at DESC);
