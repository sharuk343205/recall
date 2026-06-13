-- ReCall MVP Database Schema
-- PostgreSQL 16+
-- No pgvector, no embeddings

-- Captures (raw text input)
CREATE TABLE captures (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_text TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'text',
    why_it_matters TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- AI-extracted knowledge points
CREATE TABLE extracted_points (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    capture_id UUID NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    content_type TEXT NOT NULL, -- 'fact' | 'concept' | 'list' | 'comparison' | 'procedure'
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Review questions with FSRS state
CREATE TABLE questions (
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
CREATE TABLE review_logs (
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
CREATE INDEX idx_questions_due ON questions (state, due);
CREATE INDEX idx_review_logs_question ON review_logs (question_id, reviewed_at DESC);
CREATE INDEX idx_captures_created ON captures (created_at DESC);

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
