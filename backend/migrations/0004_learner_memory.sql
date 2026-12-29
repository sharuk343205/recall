-- What the learner gets wrong. ReCall uses it to act differently next time: the tutor checks
-- old mix-ups again, and grading can point out a repeated one.
CREATE TABLE IF NOT EXISTS mixups (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    said TEXT NOT NULL,              -- the wrong belief
    correction TEXT NOT NULL,        -- how it really is
    question_id UUID UNIQUE REFERENCES questions(id) ON DELETE CASCADE,  -- NULL: came up in conversation
    times_seen INT NOT NULL DEFAULT 1,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ          -- they later got it right by themselves
);
CREATE INDEX IF NOT EXISTS idx_mixups_open ON mixups (last_seen_at DESC) WHERE resolved_at IS NULL;

-- What was said in a call, and what the tutor should remember of it.
-- summary: NULL = not written yet, '' = nothing worth remembering.
ALTER TABLE voice_sessions ADD COLUMN IF NOT EXISTS transcript JSONB;
ALTER TABLE voice_sessions ADD COLUMN IF NOT EXISTS summary TEXT;
ALTER TABLE voice_sessions ADD COLUMN IF NOT EXISTS next_step TEXT;
ALTER TABLE voice_sessions ADD COLUMN IF NOT EXISTS memory_attempts INT NOT NULL DEFAULT 0;
