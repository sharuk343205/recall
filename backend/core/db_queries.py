"""
All raw SQL queries using asyncpg.
Parameterized queries only — no string concatenation.
"""
import uuid
from datetime import datetime, timedelta
from typing import Any, Union
import asyncpg

# Type alias: functions accept either a Pool or a Connection
PoolOrConn = Union[asyncpg.Pool, asyncpg.Connection]


def _uid(value: Any) -> uuid.UUID:
    """
    Coerce an id to a UUID for query binding.
    Accepts either a string or an already-parsed UUID — Pydantic models that declare
    a field as uuid.UUID hand us the latter, and uuid.UUID() rejects its own type.
    """
    return value if isinstance(value, uuid.UUID) else uuid.UUID(value)


async def _acquire(pool_or_conn: PoolOrConn):
    """Context manager that acquires a connection from a pool, or yields the connection directly."""
    if isinstance(pool_or_conn, asyncpg.Pool):
        return pool_or_conn.acquire()
    # Wrap a raw connection in a passthrough async context manager
    class _PassThrough:
        async def __aenter__(self):
            return pool_or_conn
        async def __aexit__(self, *args):
            pass
    return _PassThrough()


# ============================================================
# CAPTURE QUERIES
# ============================================================

async def insert_capture(
    pool_or_conn: PoolOrConn,
    raw_text: str,
    source_type: str,
    why_it_matters: str | None,
    source_url: str | None = None,
    lease: timedelta = timedelta(minutes=5),
) -> str:
    """
    Insert a raw capture, marked as being processed, and return its UUID.
    If nothing finishes it before `lease` runs out, the background worker takes over.
    """
    capture_id = str(uuid.uuid4())
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            """
            INSERT INTO captures (id, raw_text, source_type, why_it_matters, source_url,
                                  processing_status, attempts, next_retry_at)
            VALUES ($1, $2, $3, $4, $5, 'pending', 1, NOW() + $6)
            """,
            _uid(capture_id), raw_text, source_type, why_it_matters, source_url, lease,
        )
    return capture_id


async def insert_extracted_point(
    pool_or_conn: PoolOrConn,
    capture_id: str,
    content: str,
    content_type: str,
    embedding: list[float] | None = None,
) -> str:
    """Insert an extracted knowledge point and return its UUID."""
    point_id = str(uuid.uuid4())
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            """
            INSERT INTO extracted_points (id, capture_id, content, content_type, embedding)
            VALUES ($1, $2, $3, $4, $5)
            """,
            _uid(point_id), _uid(capture_id), content, content_type, embedding,
        )
    return point_id


async def insert_question(
    pool_or_conn: PoolOrConn,
    extracted_point_id: str,
    question_text: str,
    answer_text: str,
    question_type: str,
    technique_used: str | None,
    mnemonic_hint: str | None,
    fsrs_state: dict,
    category: str | None = None,
) -> str:
    """Insert a question with FSRS initial state and return its UUID."""
    question_id = str(uuid.uuid4())
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            """
            INSERT INTO questions (
                id, extracted_point_id, question_text, answer_text,
                question_type, technique_used, mnemonic_hint,
                due, stability, difficulty, step, state, last_review,
                category
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            """,
            _uid(question_id),
            _uid(extracted_point_id),
            question_text,
            answer_text,
            question_type,
            technique_used,
            mnemonic_hint,
            fsrs_state["due"],
            fsrs_state["stability"],
            fsrs_state["difficulty"],
            fsrs_state["step"],
            fsrs_state["state"],
            fsrs_state["last_review"],
            category,
        )
    return question_id


# ============================================================
# REVIEW QUERIES
# ============================================================

# Lapsed cards first, then cards mid-learning, then overdue reviews, then new ones.
_DUE_ORDER = """
    CASE WHEN last_review IS NULL THEN 4
         WHEN state = 3 THEN 1
         WHEN state = 1 THEN 2
         ELSE 3 END,
    due
"""


async def get_due_questions(
    pool: asyncpg.Pool, limit: int = 20, categories: list[str] | None = None,
) -> list[dict]:
    """Questions whose due time has come, optionally only in some categories."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT id, question_text, question_type, mnemonic_hint, technique_used,
                   state, step, due, stability, difficulty, last_review, category
            FROM active_questions
            WHERE due <= NOW() AND ($2::text[] IS NULL OR category = ANY($2))
            ORDER BY {_DUE_ORDER}
            LIMIT $1
            """,
            limit, categories,
        )
    return [dict(r) for r in rows]


async def count_due_questions(pool: asyncpg.Pool, categories: list[str] | None = None) -> int:
    """Count questions currently due for review."""
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """
            SELECT COUNT(*) FROM active_questions
            WHERE due <= NOW() AND ($1::text[] IS NULL OR category = ANY($1))
            """,
            categories,
        )


async def get_question_by_id(pool: asyncpg.Pool, question_id: str) -> dict | None:
    """Fetch a single question by ID (includes FSRS state + answer)."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, question_text, answer_text, question_type,
                   technique_used, mnemonic_hint,
                   due, stability, difficulty, step, state, last_review
            FROM questions
            WHERE id = $1
            """,
            _uid(question_id),
        )
    return dict(row) if row else None


async def get_question_for_update(conn: asyncpg.Connection, question_id: str) -> dict | None:
    """Fetch a single question by ID with FOR UPDATE row lock (use inside a transaction)."""
    row = await conn.fetchrow(
        """
        SELECT id, question_text, answer_text, question_type,
               technique_used, mnemonic_hint,
               due, stability, difficulty, step, state, last_review
        FROM questions
        WHERE id = $1
        FOR UPDATE
        """,
        _uid(question_id),
    )
    return dict(row) if row else None


async def update_question_fsrs_state(
    pool_or_conn: PoolOrConn,
    question_id: str,
    fsrs_state: dict,
) -> None:
    """Update a question's FSRS state after a review."""
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            """
            UPDATE questions
            SET due = $2, stability = $3, difficulty = $4,
                step = $5, state = $6, last_review = $7
            WHERE id = $1
            """,
            _uid(question_id),
            fsrs_state["due"],
            fsrs_state["stability"],
            fsrs_state["difficulty"],
            fsrs_state["step"],
            fsrs_state["state"],
            fsrs_state["last_review"],
        )


async def insert_review_log(
    pool_or_conn: PoolOrConn,
    question_id: str,
    rating: int,
    old_state: int,
    old_stability: float | None,
    old_difficulty: float | None,
    user_answer: str | None = None,
    ai_feedback: str | None = None,
    suggested_rating: int | None = None,
    source: str = "text",
    attempts: int = 1,
    hint_used: bool = False,
) -> None:
    """Insert a review log entry recording the BEFORE state + rating applied."""
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            """
            INSERT INTO review_logs (
                id, question_id, rating, state,
                stability, difficulty, user_answer, ai_feedback, reviewed_at,
                suggested_rating, source, attempts, hint_used
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW(), $9, $10, $11, $12)
            """,
            uuid.uuid4(),
            _uid(question_id),
            rating,
            old_state,
            old_stability,
            old_difficulty,
            user_answer,
            ai_feedback,
            suggested_rating,
            source,
            attempts,
            hint_used,
        )


# ============================================================
# STATS QUERIES
# ============================================================

# Consecutive days up to today. Today not being done yet does not break the run:
# it only ends once a whole day has been missed.
_STREAK_SQL = """
    WITH days AS (SELECT DISTINCT {day} AS d FROM {table} WHERE {day} <= CURRENT_DATE),
    runs AS (SELECT d, d - (ROW_NUMBER() OVER (ORDER BY d))::int AS run FROM days)
    SELECT COUNT(*) FROM runs
    WHERE run = (SELECT run FROM runs WHERE d >= CURRENT_DATE - 1 ORDER BY d DESC LIMIT 1)
"""
_REVIEW_STREAK_SQL = _STREAK_SQL.format(day="reviewed_at::date", table="review_logs")
_REFLECTION_STREAK_SQL = _STREAK_SQL.format(day="reflected_on", table="reflections")


async def get_dashboard_stats(pool: asyncpg.Pool) -> dict:
    """Get dashboard statistics."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                (SELECT COUNT(*) FROM active_questions WHERE due <= NOW()) AS due_today,
                (SELECT COUNT(*) FROM captures) AS total_captures,
                (SELECT COUNT(*) FROM active_questions) AS total_questions,
                (SELECT COUNT(*) FROM review_logs WHERE reviewed_at >= CURRENT_DATE) AS reviews_today,
                (SELECT ROUND(AVG((rating >= 3)::int) * 100, 1) FROM review_logs) AS retention_rate,
                (SELECT COUNT(*) FROM captures
                 WHERE processing_status LIKE '%failed') AS failed_captures,
                (SELECT COUNT(*) FROM memory_suggestions WHERE status = 'open') AS open_suggestions,
                EXISTS (SELECT 1 FROM reflections WHERE reflected_on = CURRENT_DATE) AS reflection_completed_today
            """
        )
        streak = await conn.fetchval(_REVIEW_STREAK_SQL)
        reflection_streak = await conn.fetchval(_REFLECTION_STREAK_SQL)
        teach = await conn.fetchrow(
            """
            SELECT id, topic FROM teach_sessions
            WHERE status <> 'complete' AND created_at > NOW() - INTERVAL '14 days'
            ORDER BY created_at DESC LIMIT 1
            """
        )

    stats = dict(row)
    rate = stats["retention_rate"]
    stats["retention_rate"] = float(rate) if rate is not None else None
    stats["streak_days"] = streak
    stats["reflection_streak"] = reflection_streak
    stats["active_teach_session"] = (
        {"session_id": str(teach["id"]), "topic": teach["topic"]} if teach else None
    )
    return stats


# ============================================================
# CAPTURE LIST/DETAIL QUERIES
# ============================================================

async def list_captures(pool: asyncpg.Pool, limit: int = 20, offset: int = 0) -> list[dict]:
    """List recent captures with fact count."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.id, c.raw_text, c.source_type, c.created_at, c.processing_status,
                   (SELECT COUNT(*) FROM extracted_points ep WHERE ep.capture_id = c.id)
                 + (SELECT COUNT(*) FROM point_sources ps WHERE ps.capture_id = c.id) AS facts_count,
                   ARRAY(SELECT t.name FROM capture_tags ct JOIN tags t ON t.id = ct.tag_id
                         WHERE ct.capture_id = c.id ORDER BY t.name) AS tags
            FROM captures c
            ORDER BY c.created_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit, offset,
        )
    return [dict(r) for r in rows]


async def get_capture_detail(pool: asyncpg.Pool, capture_id: str) -> dict | None:
    """Get a capture with its extracted facts and questions."""
    uid = _uid(capture_id)
    async with pool.acquire() as conn:
        capture = await conn.fetchrow(
            """
            SELECT id, raw_text, source_type, source_url, why_it_matters, created_at,
                   processing_status, next_retry_at
            FROM captures WHERE id = $1
            """,
            uid,
        )
        if not capture:
            return None

        facts = await conn.fetch(
            """
            SELECT p.id, p.content, p.content_type, p.created_at,
                   p.capture_id <> $1 AS from_other_capture,
                   (SELECT COUNT(*) FROM point_sources ps WHERE ps.point_id = p.id) AS also_seen,
                   n.content AS replaced_by
            FROM extracted_points p
            LEFT JOIN extracted_points n ON n.id = p.superseded_by
            WHERE p.capture_id = $1
               OR p.id IN (SELECT point_id FROM point_sources WHERE capture_id = $1)
            ORDER BY from_other_capture, p.created_at
            """,
            uid,
        )
        questions = await conn.fetch(
            """
            SELECT q.id, q.question_text, q.answer_text, q.question_type,
                   q.technique_used, q.mnemonic_hint, q.state, q.due
            FROM active_questions q
            JOIN extracted_points ep ON q.extracted_point_id = ep.id
            WHERE ep.capture_id = $1
               OR ep.id IN (SELECT point_id FROM point_sources WHERE capture_id = $1)
            ORDER BY q.created_at
            """,
            uid,
        )

        tags = await conn.fetch(
            """
            SELECT t.name
            FROM tags t
            JOIN capture_tags ct ON ct.tag_id = t.id
            WHERE ct.capture_id = $1
            ORDER BY t.name
            """,
            uid,
        )

    return {
        "capture": dict(capture),
        "facts": [dict(f) for f in facts],
        "questions": [dict(q) for q in questions],
        "tags": [r["name"] for r in tags],
    }


# ============================================================
# EMBEDDING / VECTOR SEARCH QUERIES
# ============================================================

# For a note that shares only some words with the question. Measured on 587 pieces of text:
# without it unrelated questions got results, at 0.3 good matches were lost.
KEYWORD_MIN_SIMILARITY = 0.2


async def search_memory(
    pool: asyncpg.Pool,
    query_embedding: list[float],
    query_text: str,
    limit: int = 5,
    min_similarity: float = 0.3,
    candidate_pool: int = 50,
    rrf_k: int = 60,
    hybrid: bool = True,
) -> list[dict]:
    """
    Search facts and the original text they came from.

    Four ranked lists (facts and raw text, each by meaning and by keyword) are fused
    with Reciprocal Rank Fusion: every list adds 1/(rrf_k + rank). Keyword search finds
    names and jargon that vectors miss; raw text finds details extraction left out.
    A row must contain every word, or one of the words and be a little alike, or be at
    least `min_similarity` alike. So a whole question can match by keyword too, and an
    unrelated one returns nothing instead of the least bad guesses.
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            WITH q AS (
                SELECT websearch_to_tsquery('english', $2) AS every_word,
                       replace(plainto_tsquery('english', $2)::text, ' & ', ' | ')::tsquery AS tsq
            ),
            items AS (
                SELECT id, capture_id, content, content_type, embedding, fts
                FROM extracted_points WHERE superseded_at IS NULL
                UNION ALL
                SELECT id, capture_id, content, 'original text', embedding, fts FROM capture_chunks
            ),
            vec AS (
                (SELECT id, ROW_NUMBER() OVER (ORDER BY embedding <=> $1) AS rnk
                 FROM extracted_points
                 WHERE superseded_at IS NULL AND embedding IS NOT NULL
                   AND 1 - (embedding <=> $1) >= $4
                 ORDER BY embedding <=> $1 LIMIT $5)
                UNION ALL
                (SELECT id, ROW_NUMBER() OVER (ORDER BY embedding <=> $1) AS rnk
                 FROM capture_chunks
                 WHERE embedding IS NOT NULL AND 1 - (embedding <=> $1) >= $4
                 ORDER BY embedding <=> $1 LIMIT $5)
            ),
            kw AS (
                (SELECT id, ROW_NUMBER() OVER (ORDER BY ts_rank_cd(fts, tsq) DESC) AS rnk
                 FROM extracted_points, q
                 WHERE $7 AND superseded_at IS NULL AND fts @@ tsq
                   AND (fts @@ every_word OR 1 - (embedding <=> $1) >= $8)
                 ORDER BY rnk LIMIT $5)
                UNION ALL
                (SELECT id, ROW_NUMBER() OVER (ORDER BY ts_rank_cd(fts, tsq) DESC) AS rnk
                 FROM capture_chunks, q
                 WHERE $7 AND fts @@ tsq
                   AND (fts @@ every_word OR 1 - (embedding <=> $1) >= $8)
                 ORDER BY rnk LIMIT $5)
            ),
            fused AS (
                SELECT id, SUM(1.0 / ($6 + rnk)) AS rrf_score
                FROM (SELECT * FROM vec UNION ALL SELECT * FROM kw) ranked
                GROUP BY id
            )
            SELECT i.id, i.content, i.content_type, i.capture_id, f.rrf_score,
                   1 - (i.embedding <=> $1) AS similarity,
                   c.source_type AS capture_source_type,
                   c.created_at AS capture_created_at
            FROM fused f
            JOIN items i ON i.id = f.id
            JOIN captures c ON c.id = i.capture_id
            ORDER BY f.rrf_score DESC
            LIMIT $3
            """,
            query_embedding, query_text, limit, min_similarity, candidate_pool, rrf_k, hybrid,
            KEYWORD_MIN_SIMILARITY,
        )
    return [dict(row) for row in rows]


# ============================================================
# QUESTION MANAGEMENT QUERIES
# ============================================================

_ALLOWED_SORT_FIELDS = {"created_at", "due", "stability", "difficulty"}
_ALLOWED_ORDERS = {"asc", "desc"}


def _build_question_filters(
    search: str | None,
    question_type: str | None,
    state: int | None,
    capture_id: str | None,
    tag: str | None,
) -> tuple[str, list]:
    """Build WHERE clause and params for question list/count queries."""
    conditions = []
    params: list = []
    idx = 1

    if search:
        conditions.append(f"(q.question_text ILIKE ${idx} OR q.answer_text ILIKE ${idx})")
        params.append(f"%{search}%")
        idx += 1

    if question_type:
        conditions.append(f"q.question_type = ${idx}")
        params.append(question_type)
        idx += 1

    if state is not None:
        conditions.append(f"q.state = ${idx}")
        params.append(state)
        idx += 1

    if capture_id:
        conditions.append(f"ep.capture_id = ${idx}")
        params.append(_uid(capture_id))
        idx += 1

    if tag:
        conditions.append(f"""EXISTS (
            SELECT 1 FROM capture_tags ct
            JOIN tags t ON t.id = ct.tag_id
            WHERE ct.capture_id = ep.capture_id AND t.name = ${idx}
        )""")
        params.append(tag)
        idx += 1

    where = " AND ".join(conditions) if conditions else "TRUE"
    return where, params


async def list_questions(
    pool: asyncpg.Pool,
    limit: int = 20,
    offset: int = 0,
    search: str | None = None,
    question_type: str | None = None,
    state: int | None = None,
    sort: str = "created_at",
    order: str = "desc",
    capture_id: str | None = None,
    tag: str | None = None,
) -> list[dict]:
    """List questions with filtering, sorting, and pagination."""
    sort_field = sort if sort in _ALLOWED_SORT_FIELDS else "created_at"
    sort_order = order.upper() if order.lower() in _ALLOWED_ORDERS else "DESC"

    where, params = _build_question_filters(search, question_type, state, capture_id, tag)
    next_idx = len(params) + 1

    sql = f"""
        SELECT q.id, q.question_text, q.answer_text, q.question_type,
               q.technique_used, q.mnemonic_hint,
               q.state, q.due, q.stability, q.difficulty, q.last_review, q.created_at,
               ep.capture_id,
               LEFT(c.raw_text, 100) AS source_text,
               COALESCE(rl_agg.review_count, 0) AS review_count,
               rl_agg.last_rating
        FROM active_questions q
        JOIN extracted_points ep ON q.extracted_point_id = ep.id
        JOIN captures c ON ep.capture_id = c.id
        LEFT JOIN LATERAL (
            SELECT COUNT(*) AS review_count,
                   (SELECT rating FROM review_logs
                    WHERE question_id = q.id
                    ORDER BY reviewed_at DESC LIMIT 1) AS last_rating
            FROM review_logs WHERE question_id = q.id
        ) rl_agg ON TRUE
        WHERE {where}
        ORDER BY q.{sort_field} {sort_order}
        LIMIT ${next_idx} OFFSET ${next_idx + 1}
    """
    params.extend([limit, offset])

    async with pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)
    return [dict(r) for r in rows]


async def count_questions(
    pool: asyncpg.Pool,
    search: str | None = None,
    question_type: str | None = None,
    state: int | None = None,
    capture_id: str | None = None,
    tag: str | None = None,
) -> int:
    """Count questions matching filters."""
    where, params = _build_question_filters(search, question_type, state, capture_id, tag)

    sql = f"""
        SELECT COUNT(*)
        FROM active_questions q
        JOIN extracted_points ep ON q.extracted_point_id = ep.id
        WHERE {where}
    """

    async with pool.acquire() as conn:
        return await conn.fetchval(sql, *params)


async def get_question_detail(pool: asyncpg.Pool, question_id: str) -> dict | None:
    """Get a single question with full stats, review logs, and capture info."""
    uid = _uid(question_id)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT q.id, q.question_text, q.answer_text, q.question_type,
                   q.technique_used, q.mnemonic_hint,
                   q.state, q.due, q.stability, q.difficulty, q.last_review, q.created_at,
                   ep.capture_id, ep.content AS extracted_point_content,
                   c.raw_text AS capture_raw_text,
                   LEFT(c.raw_text, 100) AS source_text
            FROM questions q
            JOIN extracted_points ep ON q.extracted_point_id = ep.id
            JOIN captures c ON ep.capture_id = c.id
            WHERE q.id = $1
            """,
            uid,
        )
        if not row:
            return None

        logs = await conn.fetch(
            """
            SELECT rating, suggested_rating, user_answer, ai_feedback, reviewed_at
            FROM review_logs
            WHERE question_id = $1
            ORDER BY reviewed_at DESC
            """,
            uid,
        )

        review_count = len(logs)
        last_rating = logs[0]["rating"] if logs else None
        total_reviews = len(logs)
        good_reviews = sum(1 for l in logs if l["rating"] >= 3)
        accuracy_rate = round(good_reviews * 100.0 / total_reviews, 1) if total_reviews > 0 else None

    result = dict(row)
    result["review_logs"] = [dict(l) for l in logs]
    result["review_count"] = review_count
    result["last_rating"] = last_rating
    result["accuracy_rate"] = accuracy_rate
    return result


async def update_question_fields(
    pool: asyncpg.Pool,
    question_id: str,
    updates: dict,
) -> dict | None:
    """Partially update a question's editable fields. Returns updated row."""
    allowed = {"question_text", "answer_text", "mnemonic_hint", "question_type"}
    filtered = {k: v for k, v in updates.items() if k in allowed and v is not None}
    if not filtered:
        return await get_question_by_id(pool, question_id)

    set_parts = []
    params = [_uid(question_id)]
    for i, (col, val) in enumerate(filtered.items(), start=2):
        set_parts.append(f"{col} = ${i}")
        params.append(val)

    sql = f"""
        UPDATE questions SET {', '.join(set_parts)}
        WHERE id = $1
        RETURNING id, question_text, answer_text, question_type,
                  technique_used, mnemonic_hint,
                  due, stability, difficulty, step, state, last_review, created_at
    """

    async with pool.acquire() as conn:
        row = await conn.fetchrow(sql, *params)
    return dict(row) if row else None


async def delete_question(pool: asyncpg.Pool, question_id: str) -> bool:
    """Delete a single question. Returns True if deleted."""
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM questions WHERE id = $1",
            _uid(question_id),
        )
    return result == "DELETE 1"


async def bulk_delete_questions(pool: asyncpg.Pool, question_ids: list[str]) -> int:
    """Delete multiple questions. Returns count of deleted rows."""
    uuids = [_uid(qid) for qid in question_ids]
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM questions WHERE id = ANY($1::uuid[])",
            uuids,
        )
    # result looks like "DELETE N"
    return int(result.split(" ")[1])


async def reschedule_question(
    pool: asyncpg.Pool, question_id: str, due: datetime, reset: bool = False,
) -> dict | None:
    """
    Move a question's due time. With `reset` it also starts over as a new card.
    The review history is kept either way. Returns the updated row.
    """
    forget = (
        ", state = 1, step = 0, stability = NULL, difficulty = NULL, last_review = NULL"
        if reset else ""
    )
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            UPDATE questions SET due = $2{forget}
            WHERE id = $1
            RETURNING id, question_text, state, due, step
            """,
            _uid(question_id), due,
        )
    return dict(row) if row else None


async def get_question_stats_summary(pool: asyncpg.Pool) -> dict:
    """Get question bank overview stats."""
    async with pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM active_questions")

        by_type = await conn.fetch(
            "SELECT question_type, COUNT(*) AS count FROM active_questions GROUP BY question_type"
        )

        by_state = await conn.fetch(
            "SELECT state, COUNT(*) AS count FROM active_questions GROUP BY state"
        )

        avgs = await conn.fetchrow(
            "SELECT AVG(difficulty) AS avg_difficulty, AVG(stability) AS avg_stability FROM active_questions"
        )

        most_failed = await conn.fetch(
            """
            SELECT q.id, q.question_text,
                   ROUND(COUNT(*) FILTER (WHERE rl.rating >= 3) * 100.0 / NULLIF(COUNT(*), 0), 1) AS accuracy_rate
            FROM active_questions q
            JOIN review_logs rl ON rl.question_id = q.id
            GROUP BY q.id, q.question_text
            HAVING COUNT(*) >= 2
            ORDER BY accuracy_rate ASC
            LIMIT 5
            """
        )

    return {
        "total_questions": total or 0,
        "by_type": [dict(r) for r in by_type],
        "by_state": [dict(r) for r in by_state],
        "avg_difficulty": float(avgs["avg_difficulty"]) if avgs["avg_difficulty"] is not None else None,
        "avg_stability": float(avgs["avg_stability"]) if avgs["avg_stability"] is not None else None,
        "most_failed": [dict(r) for r in most_failed],
    }


# ============================================================
# TAG QUERIES
# ============================================================

async def list_all_tags(pool: asyncpg.Pool) -> list[dict]:
    """List all tags with usage counts."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT t.id, t.name, COUNT(ct.capture_id) AS count
            FROM tags t
            LEFT JOIN capture_tags ct ON ct.tag_id = t.id
            GROUP BY t.id, t.name
            ORDER BY count DESC, t.name ASC
            """
        )
    return [{"id": str(r["id"]), "name": r["name"], "count": r["count"]} for r in rows]


async def set_capture_tags(
    pool_or_conn: PoolOrConn,
    capture_id: str,
    tag_names: list[str],
) -> list[str]:
    """
    Set tags for a capture (replaces existing).
    Creates new tags if they don't exist.
    Returns the final list of tag names.
    """
    async with await _acquire(pool_or_conn) as conn:
        uid = _uid(capture_id)

        # Remove existing tags for this capture
        await conn.execute(
            "DELETE FROM capture_tags WHERE capture_id = $1", uid
        )

        if not tag_names:
            return []

        result_tags = []
        for name in tag_names:
            name = name.strip()
            if not name:
                continue
            # Upsert the tag
            tag_id = await conn.fetchval(
                """
                INSERT INTO tags (id, name)
                VALUES ($1, $2)
                ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
                RETURNING id
                """,
                uuid.uuid4(), name,
            )
            # Link to capture
            await conn.execute(
                """
                INSERT INTO capture_tags (capture_id, tag_id)
                VALUES ($1, $2)
                ON CONFLICT DO NOTHING
                """,
                uid, tag_id,
            )
            result_tags.append(name)

        return result_tags


# ============================================================
# TOPIC QUERIES
# ============================================================

async def get_topic_coverage(pool: asyncpg.Pool) -> dict:
    """Get question coverage stats grouped by category."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT q.category,
                   COUNT(*) AS total_questions,
                   COUNT(*) FILTER (WHERE q.last_review IS NOT NULL) AS reviewed_count,
                   COUNT(*) FILTER (WHERE q.state = 2) AS mastered_count,
                   COUNT(*) FILTER (WHERE r.retention < 0.7) AS weak_count,
                   MAX(q.last_review) AS last_reviewed
            FROM active_questions q
            LEFT JOIN LATERAL (
                SELECT AVG((rating >= 3)::int) AS retention FROM review_logs
                WHERE question_id = q.id AND reviewed_at >= NOW() - INTERVAL '30 days'
            ) r ON TRUE
            WHERE q.category IS NOT NULL
            GROUP BY q.category
            ORDER BY q.category
            """
        )
        uncategorized = await conn.fetchval(
            "SELECT COUNT(*) FROM active_questions WHERE category IS NULL"
        )
    return {"categories": [dict(r) for r in rows], "uncategorized_count": uncategorized}


async def get_weak_categories(pool: asyncpg.Pool) -> list[dict]:
    """Get categories with low retention for weakness detection."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            WITH category_stats AS (
                SELECT
                    q.category,
                    COUNT(DISTINCT q.id) AS total_questions,
                    AVG(CASE WHEN rl.rating >= 3 THEN 1.0 ELSE 0.0 END) AS avg_retention,
                    AVG(CASE WHEN rl.rating = 1 THEN 1.0 ELSE 0.0 END) AS fail_rate
                FROM active_questions q
                JOIN review_logs rl ON rl.question_id = q.id
                WHERE q.category IS NOT NULL
                  AND rl.reviewed_at >= NOW() - INTERVAL '30 days'
                GROUP BY q.category
                HAVING COUNT(DISTINCT q.id) >= 3
            )
            SELECT
                category,
                total_questions,
                avg_retention,
                fail_rate,
                CASE
                    WHEN avg_retention >= 0.85 THEN 'You''re strong here'
                    WHEN avg_retention >= 0.70 THEN 'Review more'
                    ELSE 'Practice daily'
                END AS suggested_action
            FROM category_stats
            ORDER BY avg_retention ASC
            """
        )
    return [dict(r) for r in rows]


# -- Streak Queries --

async def get_streak_info(pool: asyncpg.Pool) -> dict:
    """Get current/longest streak and milestones."""
    async with pool.acquire() as conn:
        # Current streak
        current_streak = await conn.fetchval(_REVIEW_STREAK_SQL)

        # Longest streak
        longest_streak = await conn.fetchval(
            """
            WITH review_dates AS (
                SELECT DISTINCT reviewed_at::date AS review_date FROM review_logs ORDER BY review_date
            ),
            streak_groups AS (
                SELECT review_date,
                       review_date - (ROW_NUMBER() OVER (ORDER BY review_date))::int * INTERVAL '1 day' AS grp
                FROM review_dates
            ),
            streak_lengths AS (
                SELECT COUNT(*) AS streak_length FROM streak_groups GROUP BY grp
            )
            SELECT COALESCE(MAX(streak_length), 0) FROM streak_lengths
            """
        ) or 0

        # streak_at_risk: no reviews today
        reviews_today = await conn.fetchval(
            "SELECT COUNT(*) FROM review_logs WHERE reviewed_at::date = CURRENT_DATE"
        ) or 0
        streak_at_risk = reviews_today == 0

        # Milestones achieved
        milestones = await conn.fetch(
            "SELECT milestone, achieved_at FROM streak_milestones ORDER BY milestone"
        )

    return {
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "streak_at_risk": streak_at_risk,
        "milestones": [dict(m) for m in milestones],
    }


async def insert_streak_milestone(pool: asyncpg.Pool, milestone: int) -> None:
    """Insert a new streak milestone if not already achieved."""
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO streak_milestones (id, milestone)
            VALUES ($1, $2)
            ON CONFLICT (milestone) DO NOTHING
            """,
            uuid.uuid4(), milestone,
        )


# ============================================================
# REFLECTION QUERIES
# ============================================================

async def insert_reflection(pool_or_conn: PoolOrConn, content: str) -> str:
    """Insert a new reflection. Returns its UUID."""
    reflection_id = str(uuid.uuid4())
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            "INSERT INTO reflections (id, content) VALUES ($1, $2)",
            _uid(reflection_id), content,
        )
    return reflection_id


async def update_reflection_capture(
    pool_or_conn: PoolOrConn, reflection_id: str, capture_id: str
) -> None:
    """Link a reflection to a capture."""
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            "UPDATE reflections SET capture_id = $1 WHERE id = $2",
            _uid(capture_id), _uid(reflection_id),
        )


async def has_reflected_today(pool_or_conn: PoolOrConn) -> bool:
    """Check if the user has already reflected today."""
    async with await _acquire(pool_or_conn) as conn:
        return await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM reflections WHERE reflected_on = CURRENT_DATE)"
        )


async def get_reflection_streak(pool_or_conn: PoolOrConn) -> int:
    """Get consecutive days of reflection."""
    async with await _acquire(pool_or_conn) as conn:
        return await conn.fetchval(_REFLECTION_STREAK_SQL)


async def get_last_reflection_at(pool_or_conn: PoolOrConn):
    """Get the timestamp of the most recent reflection."""
    async with await _acquire(pool_or_conn) as conn:
        return await conn.fetchval(
            "SELECT created_at FROM reflections ORDER BY created_at DESC LIMIT 1"
        )


async def list_reflections(pool_or_conn: PoolOrConn, limit: int, offset: int) -> list:
    """List reflections, newest first."""
    async with await _acquire(pool_or_conn) as conn:
        return await conn.fetch(
            "SELECT id, content, capture_id, created_at FROM reflections ORDER BY created_at DESC LIMIT $1 OFFSET $2",
            limit, offset,
        )


# ============================================================
# TEACH SESSION QUERIES
# ============================================================

async def insert_teach_session(pool_or_conn: PoolOrConn, topic: str, plan_json: dict) -> str:
    """Insert a new teach session. Returns its UUID."""
    import json as _json
    session_id = str(uuid.uuid4())
    async with await _acquire(pool_or_conn) as conn:
        await conn.execute(
            "INSERT INTO teach_sessions (id, topic, plan_json) VALUES ($1, $2, $3::jsonb)",
            _uid(session_id), topic, _json.dumps(plan_json),
        )
    return session_id


async def get_teach_session(pool_or_conn: PoolOrConn, session_id: str):
    """Get a teach session by ID."""
    async with await _acquire(pool_or_conn) as conn:
        return await conn.fetchrow(
            "SELECT id, topic, plan_json, current_chunk, status, capture_id, created_at FROM teach_sessions WHERE id = $1",
            _uid(session_id),
        )


async def get_teach_session_for_update(conn: asyncpg.Connection, session_id: str):
    """Get a teach session with FOR UPDATE lock (use inside a transaction)."""
    return await conn.fetchrow(
        "SELECT id, topic, plan_json, current_chunk, status, capture_id, created_at FROM teach_sessions WHERE id = $1 FOR UPDATE",
        _uid(session_id),
    )


async def update_teach_session_chunk(conn: asyncpg.Connection, session_id: str, chunk_index: int) -> None:
    """Advance a teach session to a new chunk index."""
    await conn.execute(
        "UPDATE teach_sessions SET current_chunk = $2, updated_at = NOW() WHERE id = $1",
        _uid(session_id), chunk_index,
    )


async def complete_teach_session(conn: asyncpg.Connection, session_id: str, capture_id: str | None) -> None:
    """Mark a teach session as complete."""
    await conn.execute(
        "UPDATE teach_sessions SET status = 'complete', capture_id = $2, updated_at = NOW() WHERE id = $1",
        _uid(session_id), _uid(capture_id) if capture_id else None,
    )


# ============================================================
# MEMORY GYM QUERIES
# ============================================================

async def insert_gym_session(
    pool_or_conn: PoolOrConn,
    exercise: str,
    score: int,
    max_score: int | None,
    level: int | None,
    duration_seconds: int | None,
    detail: dict | None,
) -> tuple[str, datetime]:
    """Insert a gym training session. Returns (id, created_at)."""
    import json as _json
    session_id = str(uuid.uuid4())
    async with await _acquire(pool_or_conn) as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO gym_sessions
                (id, exercise, score, max_score, level, duration_seconds, detail)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
            RETURNING created_at
            """,
            _uid(session_id), exercise, score, max_score, level,
            duration_seconds, _json.dumps(detail) if detail is not None else None,
        )
    return session_id, row["created_at"]


async def get_gym_best_score(pool_or_conn: PoolOrConn, exercise: str) -> int | None:
    """Return the best (max) score recorded for an exercise, or None."""
    async with await _acquire(pool_or_conn) as conn:
        return await conn.fetchval(
            "SELECT MAX(score) FROM gym_sessions WHERE exercise = $1", exercise
        )


async def list_gym_sessions(
    pool_or_conn: PoolOrConn,
    exercise: str | None,
    limit: int,
    offset: int,
) -> list:
    """List gym sessions, optionally filtered by exercise, newest first."""
    async with await _acquire(pool_or_conn) as conn:
        if exercise:
            rows = await conn.fetch(
                """
                SELECT id, exercise, score, max_score, level, duration_seconds, detail, created_at
                FROM gym_sessions WHERE exercise = $1
                ORDER BY created_at DESC LIMIT $2 OFFSET $3
                """,
                exercise, limit, offset,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT id, exercise, score, max_score, level, duration_seconds, detail, created_at
                FROM gym_sessions
                ORDER BY created_at DESC LIMIT $1 OFFSET $2
                """,
                limit, offset,
            )
    return [dict(r) for r in rows]


async def get_gym_stats(pool_or_conn: PoolOrConn) -> tuple[int, list]:
    """Return (total_sessions, per-exercise aggregates)."""
    async with await _acquire(pool_or_conn) as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM gym_sessions") or 0
        rows = await conn.fetch(
            """
            SELECT exercise,
                   MAX(score)            AS best_score,
                   MAX(level)            AS best_level,
                   COUNT(*)              AS sessions,
                   MAX(created_at)       AS last_played_at
            FROM gym_sessions
            GROUP BY exercise
            ORDER BY exercise
            """
        )
    return total, [dict(r) for r in rows]
