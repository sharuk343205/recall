-- Facts are never deleted when they change: the old one is marked replaced and
-- keeps a link to the new one.
ALTER TABLE extracted_points ADD COLUMN IF NOT EXISTS superseded_by UUID
    REFERENCES extracted_points(id) ON DELETE SET NULL;
ALTER TABLE extracted_points ADD COLUMN IF NOT EXISTS superseded_at TIMESTAMPTZ;
ALTER TABLE extracted_points ADD COLUMN IF NOT EXISTS superseded_reason TEXT;  -- 'replaced' | 'merged'
CREATE INDEX IF NOT EXISTS idx_extracted_points_active ON extracted_points (id)
    WHERE superseded_at IS NULL;

-- Every capture that mentioned a fact, beyond the one that created it.
CREATE TABLE IF NOT EXISTS point_sources (
    point_id UUID NOT NULL REFERENCES extracted_points(id) ON DELETE CASCADE,
    capture_id UUID NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (point_id, capture_id)
);

-- The original text, searchable. Extraction loses detail; this keeps it findable.
CREATE TABLE IF NOT EXISTS capture_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    capture_id UUID NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(1536),
    fts tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (capture_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_capture_chunks_fts ON capture_chunks USING gin (fts);
CREATE INDEX IF NOT EXISTS idx_capture_chunks_embedding
    ON capture_chunks USING hnsw (embedding vector_cosine_ops) WHERE embedding IS NOT NULL;

-- Pairs of facts the tidy-up thinks the user should look at.
CREATE TABLE IF NOT EXISTS memory_suggestions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind TEXT NOT NULL,                       -- 'duplicate' | 'conflict'
    keep_point_id UUID NOT NULL REFERENCES extracted_points(id) ON DELETE CASCADE,
    other_point_id UUID NOT NULL REFERENCES extracted_points(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',      -- 'open' | 'accepted' | 'dismissed'
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_suggestions_pair ON memory_suggestions
    (LEAST(keep_point_id, other_point_id), GREATEST(keep_point_id, other_point_id));

-- Questions that should come up for review: their fact has not been replaced.
CREATE OR REPLACE VIEW active_questions AS
    SELECT q.* FROM questions q
    JOIN extracted_points p ON p.id = q.extracted_point_id
    WHERE p.superseded_at IS NULL;
