-- 0101: WhatsApp. One row per confirmation message (whatsapp_messages) and one row per event that WhatsApp's
-- webhook delivered (webhook_events).
-- Developer B's number range is 0100-0199.
--
-- whatsapp_messages.outbox_id has no foreign key yet: the outbox table is not in the migrations at the moment. When A
-- adds it, add the constraint in a NEW migration, never by editing this one:
--     ALTER TABLE whatsapp_messages ADD CONSTRAINT fk_whatsapp_messages_outbox FOREIGN KEY (outbox_id) REFERENCES outbox (id);

-- The status of a message only moves forward: queued -> sent_to_api -> sent -> delivered -> read. 'failed' ends it
-- unless it was already delivered or read. The service and the webhook enforce that; the CHECK only keeps stray words out.
CREATE TABLE IF NOT EXISTS whatsapp_messages (
    outbox_id   uuid PRIMARY KEY,                    -- one message per outbox job: the guard against sending twice
    order_id    uuid        NOT NULL REFERENCES orders (id),
    wamid       text UNIQUE,                         -- WhatsApp's id of the message, once the API has accepted it
    status      text        NOT NULL CHECK (status IN ('queued', 'sent_to_api', 'sent', 'delivered', 'read', 'failed')),
    status_at   timestamptz,
    error_code  int,
    error_title text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_order ON whatsapp_messages (order_id);

-- Every event the webhook delivered. The UNIQUE key is what makes a repeated delivery harmless: the second insert of
-- the same event finds the row and does nothing. (The webhook itself is built in a later change.)
CREATE TABLE IF NOT EXISTS webhook_events (
    id          bigserial PRIMARY KEY,
    source      text        NOT NULL,                -- 'whatsapp'
    event_id    text        NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    payload     jsonb       NOT NULL,
    UNIQUE (source, event_id)
);
