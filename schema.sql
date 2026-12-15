CREATE TABLE customers (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    card_last4  TEXT NOT NULL
);

CREATE TABLE transactions (
    id           INTEGER PRIMARY KEY,
    customer_id  INTEGER NOT NULL REFERENCES customers(id),
    merchant     TEXT NOT NULL,
    amount       INTEGER NOT NULL,              
    txn_time     TEXT NOT NULL,                 
    status       TEXT NOT NULL DEFAULT 'posted'
);

CREATE TABLE disputes (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL REFERENCES transactions(id),
    reason          TEXT,
    status          TEXT NOT NULL DEFAULT 'open',   
    decision        TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE refunds (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL UNIQUE REFERENCES transactions(id),
    amount          INTEGER NOT NULL,
    approved_by     TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY,
    case_id    TEXT NOT NULL,
    step       TEXT NOT NULL,
    details    TEXT,
    timestamp  TEXT NOT NULL
);
