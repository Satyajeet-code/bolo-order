-- 0004: the items of an order. One row per product on the draft.
-- Money is a float (rupees and paise), always computed by code from Tally's selling price, never by the model.
-- The product is kept by its Tally stock item name, like the shop on the order: products are read live from Tally.

CREATE TABLE order_lines (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id    uuid             NOT NULL REFERENCES orders (id),
    item_name   text             NOT NULL CHECK (length(btrim(item_name)) > 0),  -- the Tally stock item, exact
    unit        text             NOT NULL CHECK (length(btrim(unit)) > 0),       -- Tally's unit of the item, e.g. pkt
    packets     integer          NOT NULL CHECK (packets > 0),
    unit_price  double precision NOT NULL CHECK (unit_price >= 0),  -- Tally's Standard Selling Price when it was set
    line_total  double precision NOT NULL CHECK (line_total >= 0),  -- packets x unit_price, to the paisa
    created_at  timestamptz      NOT NULL DEFAULT now(),
    updated_at  timestamptz      NOT NULL DEFAULT now()
);

-- A product is on an order once: setting it again changes the line (the salesman corrects "10" to "12").
CREATE UNIQUE INDEX uq_order_lines_item ON order_lines (order_id, lower(item_name));

CREATE TRIGGER trg_order_lines_updated BEFORE UPDATE ON order_lines FOR EACH ROW EXECUTE FUNCTION set_updated_at();
