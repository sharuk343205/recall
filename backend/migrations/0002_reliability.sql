-- Captures are stored before any AI runs, so they need a processing state.
ALTER TABLE captures ADD COLUMN IF NOT EXISTS processing_status TEXT NOT NULL DEFAULT 'complete';
    -- 'pending' | 'complete' | 'no_facts' | 'extraction_failed' | 'questions_failed'
ALTER TABLE captures ADD COLUMN IF NOT EXISTS attempts INT NOT NULL DEFAULT 0;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS next_retry_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_captures_retry ON captures (next_retry_at)
    WHERE next_retry_at IS NOT NULL;

-- Deleting a capture must not be blocked by the things that point at it.
ALTER TABLE teach_sessions DROP CONSTRAINT IF EXISTS teach_sessions_capture_id_fkey;
ALTER TABLE teach_sessions ADD CONSTRAINT teach_sessions_capture_id_fkey
    FOREIGN KEY (capture_id) REFERENCES captures(id) ON DELETE SET NULL;
ALTER TABLE reflections DROP CONSTRAINT IF EXISTS reflections_capture_id_fkey;
ALTER TABLE reflections ADD CONSTRAINT reflections_capture_id_fkey
    FOREIGN KEY (capture_id) REFERENCES captures(id) ON DELETE SET NULL;
ALTER TABLE loci_sessions DROP CONSTRAINT IF EXISTS loci_sessions_capture_id_fkey;
ALTER TABLE loci_sessions ADD CONSTRAINT loci_sessions_capture_id_fkey
    FOREIGN KEY (capture_id) REFERENCES captures(id) ON DELETE SET NULL;

-- One reflection per *local* day. The old index used UTC days, so an evening
-- reflection could count for the wrong day.
ALTER TABLE reflections ADD COLUMN IF NOT EXISTS reflected_on DATE;
UPDATE reflections SET reflected_on = (created_at AT TIME ZONE 'UTC')::date WHERE reflected_on IS NULL;
ALTER TABLE reflections ALTER COLUMN reflected_on SET DEFAULT CURRENT_DATE;
ALTER TABLE reflections ALTER COLUMN reflected_on SET NOT NULL;
DROP INDEX IF EXISTS idx_reflections_one_per_day;
CREATE UNIQUE INDEX IF NOT EXISTS idx_reflections_one_per_local_day ON reflections (reflected_on);

-- "Reset" used to write state 0, which the scheduler cannot load.
UPDATE questions SET state = 1, step = 0, stability = NULL, difficulty = NULL, last_review = NULL
WHERE state NOT IN (1, 2, 3);
ALTER TABLE questions DROP CONSTRAINT IF EXISTS questions_state_valid;
ALTER TABLE questions ADD CONSTRAINT questions_state_valid CHECK (state IN (1, 2, 3));

-- Learning preferences (single row).
CREATE TABLE IF NOT EXISTS learning_settings (
    id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
    desired_retention FLOAT NOT NULL DEFAULT 0.9 CHECK (desired_retention BETWEEN 0.7 AND 0.97),
    fsrs_parameters JSONB,              -- NULL = library defaults
    tuned_at TIMESTAMPTZ,
    tuned_on_reviews INT,
    last_tidy_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO learning_settings (id) VALUES (TRUE) ON CONFLICT DO NOTHING;

-- What the grader suggested next to what the user chose, so grading can be checked.
ALTER TABLE review_logs ADD COLUMN IF NOT EXISTS suggested_rating SMALLINT;
ALTER TABLE review_logs ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'text';  -- 'text' | 'voice'
ALTER TABLE review_logs ADD COLUMN IF NOT EXISTS attempts SMALLINT NOT NULL DEFAULT 1;
ALTER TABLE review_logs ADD COLUMN IF NOT EXISTS hint_used BOOLEAN NOT NULL DEFAULT FALSE;

-- One row per AI call: which model and prompt ran, how long, how many tokens.
CREATE TABLE IF NOT EXISTS llm_calls (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    purpose TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    input_tokens INT,
    output_tokens INT,
    latency_ms INT NOT NULL,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_created ON llm_calls (created_at DESC);
