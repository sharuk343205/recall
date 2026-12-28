"""
Memory service — keeps the stored facts free of repeats and out-of-date entries.

Facts are never deleted here. A fact that is corrected or merged is marked
superseded and linked to the one that took its place, so every change can be undone.
"""
import logging
from dataclasses import dataclass

import asyncpg
from openai import AsyncOpenAI

from core import llm
from core.db_queries import _uid
from core.text_chunks import normalise

logger = logging.getLogger(__name__)

# How alike two facts must be before the AI is asked to compare them. Deliberately
# loose: two wordings of one fact often score well under 0.9.
NEIGHBOUR_SIMILARITY = 0.60
NEIGHBOURS_PER_FACT = 4
# Without the AI's judgement, only near-identical facts count as repeats.
CERTAIN_DUPLICATE = 0.97
# Pairs the nightly tidy-up looks at.
TIDY_SIMILARITY = 0.75
TIDY_MAX_PAIRS = 15

# Only something the user wrote or said may overwrite what they already know. An
# article that disagrees is reported as a conflict instead.
PERSONAL_SOURCES = {"text", "voice", "reflection"}


@dataclass
class Decision:
    action: str = "new"  # 'new' | 'duplicate' | 'replaces' | 'conflict'
    known_id: str | None = None
    reason: str = ""


class MemoryService:
    def __init__(self, db_pool: asyncpg.Pool, openai_client: AsyncOpenAI):
        self.db_pool = db_pool
        self.openai = openai_client

    # -- while capturing -------------------------------------------------

    async def _neighbours(self, texts: list[str], vectors: list | None) -> list[list[dict]]:
        """For each text, the stored active facts it might repeat or correct."""
        result = []
        async with self.db_pool.acquire() as conn:
            for i, text in enumerate(texts):
                if vectors:
                    rows = await conn.fetch(
                        """
                        SELECT id, content, 1 - (embedding <=> $1) AS similarity
                        FROM extracted_points
                        WHERE superseded_at IS NULL AND embedding IS NOT NULL
                        ORDER BY embedding <=> $1
                        LIMIT $2
                        """,
                        vectors[i], NEIGHBOURS_PER_FACT,
                    )
                    rows = [r for r in rows if r["similarity"] >= NEIGHBOUR_SIMILARITY]
                else:
                    rows = await conn.fetch(
                        """
                        SELECT id, content, 1.0 AS similarity FROM extracted_points
                        WHERE superseded_at IS NULL AND lower(content) = lower($1) LIMIT 1
                        """,
                        text,
                    )
                result.append([dict(r) for r in rows])
        return result

    async def compare(
        self, texts: list[str], vectors: list | None, source_type: str,
    ) -> list[Decision]:
        """Decide what to do with each new fact. Never raises: unsure means 'new'."""
        decisions = [Decision() for _ in texts]
        neighbours = await self._neighbours(texts, vectors)

        undecided = []
        for i, found in enumerate(neighbours):
            same = next((n for n in found if normalise(n["content"]) == normalise(texts[i])), None)
            if same:
                decisions[i] = Decision("duplicate", str(same["id"]), "Same wording")
            elif found:
                undecided.append(i)
        if not undecided:
            return decisions

        known = list({str(n["id"]): n["content"] for i in undecided for n in neighbours[i]}.items())
        try:
            answer = await llm.compare_facts(
                self.openai, [texts[i] for i in undecided], [content for _, content in known],
            )
        except Exception as e:
            logger.warning("Fact comparison failed, using similarity only: %s", e)
            for i in undecided:
                best = neighbours[i][0]
                if best["similarity"] >= CERTAIN_DUPLICATE:
                    decisions[i] = Decision("duplicate", str(best["id"]), "Nearly identical wording")
            return decisions

        for d in answer.decisions:
            if d.action == "new" or d.known_index is None:
                continue
            if not (0 <= d.new_index < len(undecided) and 0 <= d.known_index < len(known)):
                continue
            action = d.action
            if action == "replaces" and source_type not in PERSONAL_SOURCES:
                action = "conflict"
            decisions[undecided[d.new_index]] = Decision(action, known[d.known_index][0], d.reason)
        return decisions

    # -- changes (all run on the caller's connection) ---------------------

    @staticmethod
    async def add_source(conn: asyncpg.Connection, point_id: str, capture_id: str) -> None:
        """Record that a capture mentioned a fact first learned elsewhere."""
        await conn.execute(
            """
            INSERT INTO point_sources (point_id, capture_id)
            SELECT id, $2 FROM extracted_points WHERE id = $1 AND capture_id <> $2
            ON CONFLICT DO NOTHING
            """,
            _uid(point_id), _uid(capture_id),
        )

    @staticmethod
    async def supersede(conn: asyncpg.Connection, old_id: str, new_id: str, reason: str) -> None:
        """Retire a fact in favour of another. Its questions stop coming up for review."""
        await conn.execute(
            """
            UPDATE extracted_points
            SET superseded_by = $2, superseded_at = NOW(), superseded_reason = $3
            WHERE id = $1 AND id <> $2 AND superseded_at IS NULL
            """,
            _uid(old_id), _uid(new_id), reason,
        )

    @staticmethod
    async def suggest(
        conn: asyncpg.Connection, kind: str, keep_id: str, other_id: str, reason: str,
        status: str = "open",
    ) -> bool:
        """Put a pair in front of the user, once. Returns False if it was seen before."""
        row = await conn.fetchval(
            """
            INSERT INTO memory_suggestions (kind, keep_point_id, other_point_id, reason, status)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT DO NOTHING RETURNING id
            """,
            kind, _uid(keep_id), _uid(other_id), reason or "These facts disagree.", status,
        )
        return row is not None

    # -- tidy-up ----------------------------------------------------------

    async def tidy(self) -> int:
        """
        Look for repeats and contradictions among stored facts and suggest what to do.
        Changes nothing by itself. Returns the number of new suggestions.
        """
        async with self.db_pool.acquire() as conn:
            pairs = await conn.fetch(
                """
                SELECT a.id AS a_id, a.content AS a_content, left(ca.raw_text, 1500) AS a_source,
                       b.id AS b_id, b.content AS b_content, left(cb.raw_text, 1500) AS b_source
                FROM extracted_points a
                CROSS JOIN LATERAL (
                    SELECT p.id, p.content, p.capture_id, p.embedding
                    FROM extracted_points p
                    WHERE p.superseded_at IS NULL AND p.embedding IS NOT NULL AND p.id <> a.id
                    ORDER BY p.embedding <=> a.embedding
                    LIMIT 5
                ) b
                JOIN captures ca ON ca.id = a.capture_id
                JOIN captures cb ON cb.id = b.capture_id
                WHERE a.superseded_at IS NULL AND a.embedding IS NOT NULL
                  AND 1 - (a.embedding <=> b.embedding) >= $1
                  AND NOT EXISTS (
                      SELECT 1 FROM memory_suggestions s
                      WHERE LEAST(s.keep_point_id, s.other_point_id) = LEAST(a.id, b.id)
                        AND GREATEST(s.keep_point_id, s.other_point_id) = GREATEST(a.id, b.id)
                  )
                ORDER BY a.embedding <=> b.embedding
                LIMIT $2
                """,
                TIDY_SIMILARITY, TIDY_MAX_PAIRS * 2,  # each pair can appear in both directions
            )

        found, seen = 0, set()
        for p in pairs:
            key = frozenset((p["a_id"], p["b_id"]))
            if key in seen:
                continue
            seen.add(key)
            if normalise(p["a_content"]) == normalise(p["b_content"]):
                relation, reason = "duplicate", "Both facts have the same wording."
            else:
                verdict = await llm.judge_fact_pair(
                    self.openai, p["a_content"], p["a_source"], p["b_content"], p["b_source"],
                )
                relation, reason = verdict.relation, verdict.reason
            async with self.db_pool.acquire() as conn:
                keep, other = await self._which_to_keep(conn, p["a_id"], p["b_id"])
                # 'different' is stored as dismissed so the pair is not paid for again.
                added = await self.suggest(
                    conn, relation, keep, other, reason,
                    status="dismissed" if relation == "different" else "open",
                )
            found += added and relation != "different"

        async with self.db_pool.acquire() as conn:
            await conn.execute("UPDATE learning_settings SET last_tidy_at = NOW()")
        return found

    @staticmethod
    async def _which_to_keep(conn: asyncpg.Connection, a, b) -> tuple[str, str]:
        """Keep the fact with the most review history; on a tie, the older one."""
        rows = await conn.fetch(
            """
            SELECT p.id FROM extracted_points p
            LEFT JOIN questions q ON q.extracted_point_id = p.id
            LEFT JOIN review_logs r ON r.question_id = q.id
            WHERE p.id = ANY($1::uuid[])
            GROUP BY p.id
            ORDER BY COUNT(r.id) DESC, COUNT(q.id) DESC, p.created_at
            """,
            [a, b],
        )
        return str(rows[0]["id"]), str(rows[1]["id"])

    async def list_suggestions(self) -> list[dict]:
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT s.id, s.kind, s.reason, s.created_at,
                       k.id AS keep_id, k.content AS keep_content, k.created_at AS keep_created_at,
                       o.id AS other_id, o.content AS other_content, o.created_at AS other_created_at
                FROM memory_suggestions s
                JOIN extracted_points k ON k.id = s.keep_point_id AND k.superseded_at IS NULL
                JOIN extracted_points o ON o.id = s.other_point_id AND o.superseded_at IS NULL
                WHERE s.status = 'open'
                ORDER BY s.created_at DESC
                """
            )
        return [dict(r) for r in rows]

    async def resolve(self, suggestion_id: str, keep_id: str | None) -> bool:
        """
        Act on a suggestion. `keep_id` is the fact to keep (the other is retired);
        None keeps both. Returns False if the suggestion is not open.
        """
        async with self.db_pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM memory_suggestions WHERE id = $1 AND status = 'open' FOR UPDATE",
                _uid(suggestion_id),
            )
            if not row:
                return False
            if keep_id:
                ids = [str(row["keep_point_id"]), str(row["other_point_id"])]
                if keep_id not in ids:
                    raise ValueError("That fact is not part of this suggestion")
                retired = ids[1] if keep_id == ids[0] else ids[0]
                source = await conn.fetchval(
                    "SELECT capture_id FROM extracted_points WHERE id = $1", _uid(retired),
                )
                merged = row["kind"] == "duplicate"
                await self.supersede(conn, retired, keep_id, "merged" if merged else "replaced")
                if merged:
                    await self.add_source(conn, keep_id, source)
            await conn.execute(
                "UPDATE memory_suggestions SET status = $2, resolved_at = NOW() WHERE id = $1",
                row["id"], "accepted" if keep_id else "dismissed",
            )
        return True

    async def history(self, limit: int = 50) -> list[dict]:
        """Facts that were replaced or merged, newest first."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT o.id, o.content, o.superseded_at, o.superseded_reason,
                       n.content AS replaced_by
                FROM extracted_points o
                LEFT JOIN extracted_points n ON n.id = o.superseded_by
                WHERE o.superseded_at IS NOT NULL
                ORDER BY o.superseded_at DESC LIMIT $1
                """,
                limit,
            )
        return [dict(r) for r in rows]

    async def restore(self, point_id: str) -> bool:
        """Undo a replacement or merge: the fact and its questions become active again."""
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE extracted_points
                SET superseded_by = NULL, superseded_at = NULL, superseded_reason = NULL
                WHERE id = $1 AND superseded_at IS NOT NULL
                """,
                _uid(point_id),
            )
        return result == "UPDATE 1"
