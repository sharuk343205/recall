"""
What ReCall remembers about the learner rather than about the subject: which things they mix
up, and what happened in earlier voice calls.

A mix-up is a wrong belief, not something forgotten (the review schedule handles forgetting).
It counts as fixed only when the learner gets it right unaided on a later day: repeating a
correction a minute after hearing it proves nothing. Nothing is dropped when it is fixed, so
a mix-up that comes back is recognised.
"""
import json
import logging
import uuid

import asyncpg
from openai import AsyncOpenAI

from core import budget, llm

logger = logging.getLogger(__name__)

LATER = "INTERVAL '12 hours'"        # "on a later day", without midnight mattering
SAME_SITTING = "INTERVAL '1 hour'"   # a second try right away is not a second time
MAX_TEXT = 300
KNOWN_SHOWN = 40       # mix-ups compared with a finished call
TUTOR_MIXUPS = 6       # more would distract the tutor and cost tokens in every reply
MIN_WORDS = 15         # shorter calls hold nothing to remember
MAX_CALL_CHARS = 30_000
MAX_ATTEMPTS = 3


def _line(row) -> str:
    times = f" ({row['times_seen']} times)" if row["times_seen"] > 1 else ""
    return f"Said: {row['said']} Really: {row['correction']}{times}"


class LearnerMemory:
    def __init__(self, db_pool: asyncpg.Pool, openai_client: AsyncOpenAI):
        self.db_pool = db_pool
        self.openai = openai_client

    # -- mix-ups on review questions -------------------------------------------------------

    async def mixup_on(self, question_id: str) -> str | None:
        """The open mix-up on this question. Never raises: it is an extra, not a requirement."""
        try:
            async with self.db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM mixups WHERE question_id = $1 AND resolved_at IS NULL", uuid.UUID(question_id),
                )
            return _line(row) if row else None
        except Exception as e:
            logger.warning("Could not look up earlier mix-ups: %s", e)
            return None

    async def note(self, question_id: str, said: str, correction: str) -> None:
        """Remember a wrong belief shown in an answer. Never raises."""
        if not said.strip() or not correction.strip():
            return
        try:
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    f"""
                    INSERT INTO mixups (question_id, said, correction) VALUES ($1, $2, $3)
                    ON CONFLICT (question_id) DO UPDATE SET
                        said = EXCLUDED.said, correction = EXCLUDED.correction, resolved_at = NULL,
                        times_seen = mixups.times_seen
                            + (mixups.last_seen_at < NOW() - {SAME_SITTING})::int,
                        last_seen_at = NOW()
                    """,
                    uuid.UUID(question_id), said.strip()[:MAX_TEXT], correction.strip()[:MAX_TEXT],
                )
        except Exception as e:
            logger.warning("Could not save a mix-up: %s", e)

    @staticmethod
    async def settle(conn: asyncpg.Connection, question_id: str) -> None:
        """The question was answered correctly without help."""
        await conn.execute(
            f"""
            UPDATE mixups SET resolved_at = NOW()
            WHERE question_id = $1 AND resolved_at IS NULL AND last_seen_at < NOW() - {LATER}
            """,
            uuid.UUID(question_id),
        )

    # -- voice calls -----------------------------------------------------------------------

    async def recall(self) -> dict:
        """What the tutor should have in mind when a call starts. Never raises."""
        try:
            call = await self.last_call()
            async with self.db_pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT * FROM mixups WHERE resolved_at IS NULL
                    ORDER BY times_seen DESC, last_seen_at DESC LIMIT $1
                    """,
                    TUTOR_MIXUPS,
                )
            told = None
            if call:
                when = {0: "today", 1: "yesterday"}.get(call["days_ago"], f"{call['days_ago']} days ago")
                told = f"{when}. {call['summary']}" + (f" To continue: {call['next_step']}" if call["next_step"] else "")
            return {"last_call": told, "mixups": [_line(r) for r in rows]}
        except Exception as e:
            logger.warning("Could not load the learner memory: %s", e)
            return {}

    async def last_call(self) -> dict | None:
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, started_at, summary, next_step, CURRENT_DATE - started_at::date AS days_ago
                FROM voice_sessions WHERE summary <> '' ORDER BY started_at DESC LIMIT 1
                """
            )
        return {**dict(row), "id": str(row["id"])} if row else None

    async def forget_call(self, call_id: uuid.UUID) -> bool:
        """Delete what was said. The row itself stays, because it counts the minutes used."""
        async with self.db_pool.acquire() as conn:
            done = await conn.execute(
                "UPDATE voice_sessions SET transcript = NULL, summary = '', next_step = NULL WHERE id = $1", call_id,
            )
        return done == "UPDATE 1"

    async def remember_call(self, call_id: str | uuid.UUID) -> bool:
        """Read a finished call once and keep a summary and its mix-ups. False if there is nothing to do."""
        if await budget.is_used_up(budget.AI_TOKENS):
            return False  # tomorrow, without using up one of its attempts
        async with self.db_pool.acquire() as conn:
            call = await conn.fetchrow(
                """
                UPDATE voice_sessions SET memory_attempts = memory_attempts + 1
                WHERE id = $1 AND transcript IS NOT NULL AND summary IS NULL AND memory_attempts < $2
                RETURNING id, transcript, started_at
                """,
                uuid.UUID(str(call_id)), MAX_ATTEMPTS,
            )
            if not call:
                return False
            known = await conn.fetch("SELECT * FROM mixups ORDER BY last_seen_at DESC LIMIT $1", KNOWN_SHOWN)
        said = json.loads(call["transcript"])
        if sum(len(text.split()) for who, text in said["lines"] if who == "learner") < MIN_WORDS:
            async with self.db_pool.acquire() as conn:
                await conn.execute("UPDATE voice_sessions SET summary = '' WHERE id = $1", call["id"])
            return False

        memory = await llm.remember_call(
            self.openai, "\n".join(f"{who}: {text}" for who, text in said["lines"])[-MAX_CALL_CHARS:],
            said["corrections"], [_line(k) + (" (fixed since)" if k["resolved_at"] else "") for k in known],
        )
        async with self.db_pool.acquire() as conn, conn.transaction():
            wrong_again = set()
            for m in memory.mixups[:5]:
                if not m.said.strip() or not m.correction.strip():
                    continue
                if m.known_index is not None and 0 <= m.known_index < len(known):
                    wrong_again.add(m.known_index)
                    # A mix-up already noted while grading in this same call is not counted twice.
                    await conn.execute(
                        """
                        UPDATE mixups SET resolved_at = NULL, last_seen_at = NOW(),
                               times_seen = times_seen + (last_seen_at < $2)::int
                        WHERE id = $1
                        """,
                        known[m.known_index]["id"], call["started_at"],
                    )
                else:
                    await conn.execute(
                        "INSERT INTO mixups (said, correction) VALUES ($1, $2)",
                        m.said.strip()[:MAX_TEXT], m.correction.strip()[:MAX_TEXT],
                    )
            fixed = [known[i]["id"] for i in set(memory.fixed) - wrong_again if 0 <= i < len(known)]
            await conn.execute(
                f"""
                UPDATE mixups SET resolved_at = NOW()
                WHERE id = ANY($1::uuid[]) AND resolved_at IS NULL AND last_seen_at < NOW() - {LATER}
                """,
                fixed,
            )
            # "transcript IS NOT NULL": the learner may have asked to forget the call meanwhile.
            await conn.execute(
                """
                UPDATE voice_sessions SET summary = $2, next_step = $3
                WHERE id = $1 AND transcript IS NOT NULL
                """,
                call["id"], memory.summary.strip()[:600], memory.next_step.strip()[:200] or None,
            )
        return True

    async def catch_up(self) -> None:
        """Calls whose memory could not be written when they ended."""
        async with self.db_pool.acquire() as conn:
            waiting = await conn.fetch(
                """
                SELECT id FROM voice_sessions
                WHERE summary IS NULL AND transcript IS NOT NULL AND memory_attempts < $1
                  AND ended_at < NOW() - INTERVAL '2 minutes'
                ORDER BY ended_at LIMIT 3
                """,
                MAX_ATTEMPTS,
            )
        for row in waiting:
            await self.remember_call(row["id"])

    # -- the page --------------------------------------------------------------------------

    async def list_mixups(self) -> list[dict]:
        """Open ones first, the most repeated on top."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, said, correction, question_id, times_seen, last_seen_at, resolved_at
                FROM mixups ORDER BY resolved_at IS NOT NULL, times_seen DESC, last_seen_at DESC LIMIT 100
                """
            )
        return [dict(r) for r in rows]

    async def mark_fixed(self, mixup_id: uuid.UUID) -> bool:
        async with self.db_pool.acquire() as conn:
            return await conn.execute(
                "UPDATE mixups SET resolved_at = COALESCE(resolved_at, NOW()) WHERE id = $1", mixup_id) == "UPDATE 1"

    async def delete(self, mixup_id: uuid.UUID) -> bool:
        async with self.db_pool.acquire() as conn:
            return await conn.execute("DELETE FROM mixups WHERE id = $1", mixup_id) == "DELETE 1"
