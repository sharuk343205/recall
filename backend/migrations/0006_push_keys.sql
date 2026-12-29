-- The key pair that signs reminders, made on the first start when none is configured.
CREATE TABLE IF NOT EXISTS push_keys (
    only_row BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
    private_key TEXT NOT NULL,
    public_key TEXT NOT NULL
);
