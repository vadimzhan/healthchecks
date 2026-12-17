CREATE TABLE IF NOT EXISTS delivery (
    id                  uuid PRIMARY KEY,      -- event id, also the idempotency key
    kind                text NOT NULL,
    ordering_key        text NOT NULL,
    sequence            bigint NOT NULL,
    event               jsonb,                 -- erased after the result is reported
    state               text NOT NULL DEFAULT 'pending'
                        CHECK (state IN ('pending', 'leased', 'delivered', 'dead')),
    attempts            int NOT NULL DEFAULT 0,
    next_attempt_at     timestamptz NOT NULL DEFAULT now(),
    lease_until         timestamptz,
    last_error          text NOT NULL DEFAULT '',
    permanent           boolean NOT NULL DEFAULT false,
    created_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    reported_at         timestamptz,
    report_attempts     int NOT NULL DEFAULT 0,
    next_report_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS delivery_due ON delivery (next_attempt_at)
    WHERE state IN ('pending', 'leased');
CREATE INDEX IF NOT EXISTS delivery_ordering ON delivery (ordering_key, sequence)
    WHERE state IN ('pending', 'leased');
CREATE INDEX IF NOT EXISTS delivery_unreported ON delivery (next_report_at)
    WHERE state IN ('delivered', 'dead') AND reported_at IS NULL;
