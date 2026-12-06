-- 0008: the trace of the agent's tool calls. One row per call of a tool in a voice call: which tool, whether it
-- worked, how long it took. The owner's dashboard shows the latest rows (the live trace) and their median and p95.
--
-- Only ids, our own short codes and numbers are kept: never the arguments or the result of a call, because those hold
-- shop names, products and quantities. error_message is one of the short codes the tools return ('not_read_back',
-- 'tally_unreachable', ...). order_number is the order's number (BO-1001) when the call was about a posted order.

CREATE TABLE tool_calls (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    salesman_id    uuid        NOT NULL REFERENCES users (id),
    session_id     uuid        NOT NULL,  -- the voice call
    tool           text        NOT NULL CHECK (length(tool) <= 60),
    status         text        NOT NULL CHECK (status IN ('success', 'error')),
    error_message  text        CHECK (length(error_message) <= 60),
    -- How long the call took, in milliseconds. request_approval waits for the owner, so its duration is that wait:
    -- statistics of how fast the tools answer leave it out.
    duration_ms    integer     NOT NULL CHECK (duration_ms >= 0),
    order_number   text        CHECK (length(order_number) <= 30),
    created_at     timestamptz NOT NULL DEFAULT now()  -- when the call finished
);

-- The dashboard reads a distribution's latest calls.
CREATE INDEX idx_tool_calls_distributor_recent ON tool_calls (distributor_id, created_at DESC);
