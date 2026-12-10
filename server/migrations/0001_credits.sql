CREATE TABLE orders (
    payment_id TEXT PRIMARY KEY,
    account_hash TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    credits INTEGER NOT NULL CHECK (credits > 0),
    remaining INTEGER NOT NULL DEFAULT 0 CHECK (remaining >= 0 AND remaining <= credits),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'paid', 'closed')),
    checkout_url TEXT,
    expires_at INTEGER NOT NULL DEFAULT 0,
    check_after INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX one_pending_order ON orders (account_hash) WHERE state = 'pending';
CREATE INDEX account_orders ON orders (account_hash, state);
