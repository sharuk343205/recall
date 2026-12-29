-- What was used today of the services that cost money, for the daily limits.
CREATE TABLE IF NOT EXISTS daily_usage (
    day DATE NOT NULL,
    kind TEXT NOT NULL,        -- 'ai_tokens' | 'spoken_characters'
    amount BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (day, kind)
);
