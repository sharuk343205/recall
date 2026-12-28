-- Baseline: everything the app had before versioned migrations.
-- Safe to run on an existing database: every statement is idempotent.

CREATE EXTENSION IF NOT EXISTS vector;

-- Captures (raw text input)
CREATE TABLE IF NOT EXISTS captures (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_text TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'text',
    why_it_matters TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- AI-extracted knowledge points
CREATE TABLE IF NOT EXISTS extracted_points (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    capture_id UUID NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    content_type TEXT NOT NULL, -- 'fact' | 'concept' | 'list' | 'comparison' | 'procedure'
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Review questions with FSRS state
CREATE TABLE IF NOT EXISTS questions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    extracted_point_id UUID NOT NULL REFERENCES extracted_points(id) ON DELETE CASCADE,
    question_text TEXT NOT NULL,
    answer_text TEXT NOT NULL,
    question_type TEXT NOT NULL, -- 'recall' | 'explain_back' | 'explain' | 'connect' | 'apply'
    technique_used TEXT,
    mnemonic_hint TEXT,

    -- FSRS state (per question = per card)
    due TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    stability FLOAT,
    difficulty FLOAT,
    step INT NOT NULL DEFAULT 0,
    state SMALLINT NOT NULL DEFAULT 1,   -- 1=Learning, 2=Review, 3=Relearning
    last_review TIMESTAMPTZ,

    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Review history for FSRS optimizer + analytics
CREATE TABLE IF NOT EXISTS review_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    question_id UUID NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    rating SMALLINT NOT NULL,            -- 1=Again, 2=Hard, 3=Good, 4=Easy
    state SMALLINT NOT NULL,             -- Card state at review time
    stability FLOAT,
    difficulty FLOAT,
    user_answer TEXT,
    ai_feedback TEXT,
    reviewed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for performance
CREATE INDEX IF NOT EXISTS idx_questions_due ON questions (state, due);
CREATE INDEX IF NOT EXISTS idx_review_logs_question ON review_logs (question_id, reviewed_at DESC);
CREATE INDEX IF NOT EXISTS idx_captures_created ON captures (created_at DESC);

-- ============================================================
-- Phase 3 Migration: Smart Features
-- ============================================================

-- 1. Teach Me Mode: teaching sessions
CREATE TABLE IF NOT EXISTS teach_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    topic TEXT NOT NULL,
    plan_json JSONB NOT NULL,
    current_chunk INT NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'in_progress',
    capture_id UUID REFERENCES captures(id),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Connection Questions: track which points have been connected
CREATE TABLE IF NOT EXISTS connection_questions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    question_id UUID NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    point_a_id UUID NOT NULL REFERENCES extracted_points(id) ON DELETE CASCADE,
    point_b_id UUID NOT NULL REFERENCES extracted_points(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(point_a_id, point_b_id)
);

-- 3. Evening Reflection: daily reflections
CREATE TABLE IF NOT EXISTS reflections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    content TEXT NOT NULL,
    capture_id UUID REFERENCES captures(id),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 4. Mnemonic Generation: per-fact mnemonic storage
ALTER TABLE extracted_points ADD COLUMN IF NOT EXISTS mnemonic_hint TEXT;

-- 5. URL Ingestion: source URL on captures
ALTER TABLE captures ADD COLUMN IF NOT EXISTS source_url TEXT;

-- ============================================================
-- Phase 4 Migration: Voice Agent Sessions
-- ============================================================

CREATE TABLE IF NOT EXISTS voice_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mode TEXT NOT NULL,
    duration_seconds INT,
    started_at TIMESTAMPTZ DEFAULT NOW(),
    ended_at TIMESTAMPTZ
);

-- Phase 3 Indexes
CREATE INDEX IF NOT EXISTS idx_teach_sessions_status ON teach_sessions (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_reflections_created ON reflections (created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reflections_one_per_day ON reflections (date(created_at AT TIME ZONE 'UTC'));
CREATE INDEX IF NOT EXISTS idx_connection_questions_points ON connection_questions (point_a_id, point_b_id);

-- ============================================================
-- Phase 5 Migration: Tags
-- ============================================================

CREATE TABLE IF NOT EXISTS tags (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS capture_tags (
    capture_id UUID NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    tag_id UUID NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (capture_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_tags_name ON tags (name);
CREATE INDEX IF NOT EXISTS idx_capture_tags_capture ON capture_tags (capture_id);
CREATE INDEX IF NOT EXISTS idx_capture_tags_tag ON capture_tags (tag_id);

-- ============================================================
-- Memory Gym: per-exercise training sessions (full history)
-- ============================================================

CREATE TABLE IF NOT EXISTS gym_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    exercise TEXT NOT NULL,          -- 'dual_n_back' | 'span' | 'math_ladder' | 'pattern' | 'name_face'
    score INT NOT NULL,              -- primary metric (accuracy %, digits, solved, correct)
    max_score INT,                   -- denominator when applicable (e.g. /10), nullable
    level INT,                       -- n-back N, digit span, etc., nullable
    duration_seconds INT,            -- nullable
    detail JSONB,                    -- per-exercise extra metrics
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_gym_sessions_exercise ON gym_sessions (exercise, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_gym_sessions_created ON gym_sessions (created_at DESC);

-- ============================================================
-- Hybrid search: full-text-search vector on extracted_points
-- (keyword half of vector+FTS Reciprocal Rank Fusion)
-- ============================================================

ALTER TABLE extracted_points
    ADD COLUMN IF NOT EXISTS fts tsvector
    GENERATED ALWAYS AS (to_tsvector('english', content)) STORED;

CREATE INDEX IF NOT EXISTS idx_extracted_points_fts
    ON extracted_points USING gin (fts);


-- 1. Push Notifications: subscription storage
CREATE TABLE IF NOT EXISTS notification_subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    endpoint TEXT NOT NULL UNIQUE,
    p256dh_key TEXT NOT NULL,
    auth_key TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Push Notifications: settings (single-user)
CREATE TABLE IF NOT EXISTS notification_settings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    enabled BOOLEAN NOT NULL DEFAULT true,
    review_reminder_time TEXT NOT NULL DEFAULT '09:00',
    timezone TEXT NOT NULL DEFAULT 'UTC',
    last_sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 3. Method of Loci: walkthrough sessions
CREATE TABLE IF NOT EXISTS loci_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL,
    items JSONB NOT NULL,
    palace_theme TEXT NOT NULL,
    walkthrough_json JSONB NOT NULL,
    full_narration TEXT NOT NULL,
    capture_id UUID REFERENCES captures(id),
    last_recall_score INT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_loci_sessions_created ON loci_sessions (created_at DESC);
-- Expression indexes need the expression in its own parentheses, and the expression
-- must be IMMUTABLE. reviewed_at is timestamptz, so a bare ::date depends on the
-- session TimeZone and is only STABLE — pin it to UTC to make it indexable.
CREATE INDEX IF NOT EXISTS idx_review_logs_date
    ON review_logs (((reviewed_at AT TIME ZONE 'UTC')::date));
CREATE INDEX IF NOT EXISTS idx_questions_state ON questions (state);

-- ============================================================
-- Topic category, streaks, embeddings
-- ============================================================

ALTER TABLE questions ADD COLUMN IF NOT EXISTS category TEXT;
CREATE INDEX IF NOT EXISTS idx_questions_category ON questions (category);

CREATE TABLE IF NOT EXISTS streak_milestones (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    milestone INT NOT NULL UNIQUE,
    achieved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE notification_settings
    ADD COLUMN IF NOT EXISTS streak_reminder_enabled BOOLEAN DEFAULT true;

ALTER TABLE extracted_points ADD COLUMN IF NOT EXISTS embedding vector(1536);
CREATE INDEX IF NOT EXISTS idx_extracted_points_embedding
    ON extracted_points USING hnsw (embedding vector_cosine_ops)
    WHERE embedding IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_extracted_points_capture ON extracted_points (capture_id);
