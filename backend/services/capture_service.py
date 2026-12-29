"""
Capture service — the capture pipeline.

    save the text → extract facts → compare with what is known → write questions → store

The text is saved before any AI runs, so a failure can cost a retry but never the
user's words. A failed capture is retried automatically (services/background.py);
running a capture twice is safe because facts already stored are recognised as repeats.
"""
import asyncio
import logging
import time
from datetime import timedelta

import asyncpg
from fsrs import Scheduler
from openai import AsyncOpenAI

from core import budget, llm
from core.db_queries import (
    _uid, insert_capture, insert_extracted_point, insert_question, set_capture_tags,
)
from core.embedder import embed_missing, embed_texts
from core.fsrs_engine import card_to_db_dict, create_new_card
from core.question_checks import find_problems, hint_is_safe, is_usable
from core.text_chunks import normalise, split_text
from models.capture_models import CaptureRequest, CaptureResponse, Fact, GeneratedQuestion
from services.memory_service import Decision, MemoryService

logger = logging.getLogger(__name__)

MAX_STORED_CHARS = 200_000
CHUNK_CHARS = 1200

# Text longer than one section is extracted piece by piece, so the end of a long
# article is read as carefully as the beginning.
SECTION_CHARS = 12_000
MAX_SECTIONS = 4
MAX_FACTS_LONG = 20

# While a capture is being processed its next_retry_at is pushed this far ahead. If
# the server dies meanwhile, the worker picks it up once that passes.
LEASE = timedelta(minutes=5)
RETRY_DELAYS = [timedelta(minutes=m) for m in (1, 5, 30, 120, 720)]


class CaptureBusy(Exception):
    """This capture is being processed right now."""


class CaptureService:
    def __init__(self, db_pool: asyncpg.Pool, openai_client: AsyncOpenAI, scheduler: Scheduler):
        self.db_pool = db_pool
        self.openai = openai_client
        self.scheduler = scheduler
        self.memory = MemoryService(db_pool, openai_client)

    # -- entry points ------------------------------------------------------

    async def process(
        self,
        request: CaptureRequest,
        existing_capture_id: str | None = None,
    ) -> CaptureResponse:
        """
        Save a capture and process it.

        `existing_capture_id` folds this text into a capture that already exists rather
        than creating a new row: the raw text is appended and the newly extracted facts
        and questions attach to the same capture. The voice agent calls finish_capture
        repeatedly while the user is still talking, and without this one spoken thought
        lands as several disconnected captures.
        """
        raw_text = request.raw_text.strip()
        why = request.why_it_matters.strip() if request.why_it_matters else None
        capture_id = await self._save(request, raw_text, why, existing_capture_id)
        return await self._run(capture_id, raw_text, why, request.source_type)

    async def retry(self, capture_id: str) -> CaptureResponse | None:
        """
        Process a saved capture again. Returns None if it does not exist or is already
        complete; raises CaptureBusy if someone else is working on it.
        """
        async with self.db_pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT *, next_retry_at > NOW() AS leased FROM captures WHERE id = $1 FOR UPDATE",
                _uid(capture_id),
            )
            if not row or row["processing_status"] == "complete":
                return None
            if row["processing_status"] == "pending" and row["leased"]:
                raise CaptureBusy(capture_id)
            await conn.execute(
                """
                UPDATE captures SET processing_status = 'pending', attempts = attempts + 1,
                                    next_retry_at = NOW() + $2
                WHERE id = $1
                """,
                row["id"], LEASE,
            )
        if row["processing_status"] == "questions_failed":
            return await self._retry_questions(capture_id)
        return await self._run(
            capture_id, row["raw_text"], row["why_it_matters"], row["source_type"],
        )

    # -- steps -------------------------------------------------------------

    async def _save(
        self, request: CaptureRequest, raw_text: str, why: str | None, existing: str | None,
    ) -> str:
        async with self.db_pool.acquire() as conn, conn.transaction():
            if existing:
                capture_id = existing
                full_text = await conn.fetchval(
                    """
                    UPDATE captures
                    SET raw_text = left(raw_text || ' ' || $2, $3),
                        processing_status = 'pending', attempts = 1, next_retry_at = NOW() + $4
                    WHERE id = $1
                    RETURNING raw_text
                    """,
                    _uid(capture_id), raw_text, MAX_STORED_CHARS, LEASE,
                )
                if full_text is None:
                    raise ValueError("Capture not found")
                await conn.execute("DELETE FROM capture_chunks WHERE capture_id = $1", _uid(capture_id))
            else:
                full_text = raw_text[:MAX_STORED_CHARS]
                capture_id = await insert_capture(
                    conn, full_text, request.source_type, why, request.source_url, LEASE,
                )
                if request.tags:
                    await set_capture_tags(conn, capture_id, request.tags)
            await store_chunks(conn, capture_id, full_text)
        logger.info("Capture %s saved", capture_id)
        return capture_id

    async def _run(
        self, capture_id: str, text: str, why: str | None, source_type: str,
    ) -> CaptureResponse:
        started = time.monotonic()
        try:
            facts = await self._extract(text, why)
            if not facts:
                return await self._finish(
                    capture_id, "no_facts", started,
                    message="Saved, but there was nothing specific enough to quiz you on.",
                )
            contents = [f.content for f in facts]
            try:
                vectors = await embed_texts(self.openai, contents)
            except Exception as e:
                logger.warning("Embedding failed, will be filled in later: %s", e)
                vectors = None
            decisions = await self.memory.compare(contents, vectors, source_type)
        except Exception as e:
            logger.error("Extraction failed for capture %s: %s", capture_id, e)
            return await self._finish(
                capture_id, "extraction_failed", started,
                message="Your text is saved. Finding the facts in it failed, so ReCall will try again on its own.",
            )

        fresh = [i for i, d in enumerate(decisions) if d.action != "duplicate"]
        questions: list[GeneratedQuestion] | None = []
        if fresh:
            questions = await self._write_questions([facts[i] for i in fresh])

        async with self.db_pool.acquire() as conn, conn.transaction():
            point_ids = await self._store_facts(conn, capture_id, facts, vectors, decisions)
            fresh_ids = [point_ids[i] for i in fresh]
            stored = await self._store_questions(conn, fresh_ids, questions or [])

        counts = dict(
            facts_count=len(fresh),
            questions_count=stored,
            duplicates_count=len(facts) - len(fresh),
            replaced_count=sum(d.action == "replaces" for d in decisions),
            conflicts_count=sum(d.action == "conflict" for d in decisions),
        )
        if fresh and not stored:
            return await self._finish(
                capture_id, "questions_failed", started, **counts,
                message="Your facts are saved. Writing the questions failed, so ReCall will try again on its own.",
            )
        message = None if fresh else "You already knew all of this, so nothing was added twice."
        if len(text) > SECTION_CHARS * MAX_SECTIONS:
            share = round(100 * SECTION_CHARS * MAX_SECTIONS / len(text))
            message = f"This was long: questions come from about the first {share}%. All of it is searchable."
        return await self._finish(capture_id, "complete", started, message=message, **counts)

    async def _extract(self, text: str, why: str | None) -> list[Fact]:
        """Facts in the text, without repeats inside the text itself."""
        sections = split_text(text, SECTION_CHARS) if len(text) > SECTION_CHARS else [text]
        if len(sections) > MAX_SECTIONS:
            logger.info("Long capture: reading the first %d of %d sections", MAX_SECTIONS, len(sections))
        results = await asyncio.gather(*(
            llm.extract_facts(self.openai, s, why) for s in sections[:MAX_SECTIONS]
        ))
        facts, seen = [], set()
        for fact in (f for r in results for f in r.facts):
            key = normalise(fact.content)
            if key and key not in seen:
                seen.add(key)
                facts.append(fact)
        return facts[:MAX_FACTS_LONG]

    async def _write_questions(self, facts: list[Fact]) -> list[GeneratedQuestion] | None:
        """Generate, check and correct questions. None if the AI was unavailable."""
        async with self.db_pool.acquire() as conn:
            categories = [r["category"] for r in await conn.fetch(
                """
                SELECT category FROM questions WHERE category IS NOT NULL
                GROUP BY category ORDER BY COUNT(*) DESC LIMIT 40
                """
            )]
        size = llm.MAX_FACTS_PER_CAPTURE
        batches = [facts[i:i + size] for i in range(0, len(facts), size)]
        results = await asyncio.gather(
            *(self._question_batch(b, categories) for b in batches), return_exceptions=True,
        )
        questions, failed = [], 0
        for n, result in enumerate(results):
            if isinstance(result, BaseException):
                logger.error("Question generation failed: %s", result)
                failed += 1
                continue
            for q in result:
                q.fact_index += n * size
                questions.append(q)
        return None if failed == len(results) else questions

    async def _question_batch(self, facts: list[Fact], categories: list[str]) -> list[GeneratedQuestion]:
        limit = max(5, len(facts))
        generated = await llm.generate_questions(
            self.openai, [f.model_dump() for f in facts], limit, categories,
        )
        questions = [q for q in generated.questions if 0 <= q.fact_index < len(facts)][:limit]
        if not questions:
            return []

        items = [
            {
                "index": i, "fact": facts[q.fact_index].content, "question": q.question_text,
                "answer": q.answer_text, "type": q.question_type, "hint": q.hint,
                "problems": find_problems(q.question_text, q.answer_text, q.question_type),
            }
            for i, q in enumerate(questions)
        ]
        verdicts = {}
        try:
            verdicts = {r.index: r for r in (await llm.review_questions(self.openai, items)).reviews}
        except Exception as e:
            logger.warning("Question review unavailable, using automatic checks only: %s", e)

        kept, seen = [], set()
        for i, q in enumerate(questions):
            v = verdicts.get(i)
            if v and v.verdict == "drop":
                continue
            if v and v.verdict == "rewrite" and v.question_text and v.answer_text:
                if is_usable(v.question_text, v.answer_text, q.question_type):
                    q.question_text, q.answer_text = v.question_text, v.answer_text
            key = normalise(q.question_text)
            if key in seen or not is_usable(q.question_text, q.answer_text, q.question_type):
                continue
            seen.add(key)
            if q.technique == "none" or (v and not v.hint_ok) or not hint_is_safe(q.hint, q.answer_text):
                q.technique, q.hint = "none", None
            kept.append(q)
        return kept

    async def _store_facts(
        self, conn: asyncpg.Connection, capture_id: str, facts: list[Fact],
        vectors: list | None, decisions: list[Decision],
    ) -> list[str]:
        """Store new facts and act on the comparison. Returns the point id behind each fact."""
        ids = []
        for i, (fact, d) in enumerate(zip(facts, decisions)):
            if d.action == "duplicate":
                await self.memory.add_source(conn, d.known_id, capture_id)
                ids.append(d.known_id)
                continue
            point_id = await insert_extracted_point(
                conn, capture_id, fact.content, fact.content_type, vectors[i] if vectors else None,
            )
            if d.action == "replaces":
                await self.memory.supersede(conn, d.known_id, point_id, "replaced")
            elif d.action == "conflict":
                await self.memory.suggest(conn, "conflict", point_id, d.known_id, d.reason)
            ids.append(point_id)
        return ids

    async def _store_questions(
        self, conn: asyncpg.Connection, point_ids: list[str], questions: list[GeneratedQuestion],
    ) -> int:
        for q in questions:
            category = "_".join(normalise(q.category or "").split())[:40] or "general"
            await insert_question(
                conn, point_ids[q.fact_index], q.question_text.strip(), q.answer_text.strip(),
                q.question_type, None if q.technique == "none" else q.technique, q.hint,
                card_to_db_dict(create_new_card()), category=category,
            )
        return len(questions)

    async def _retry_questions(self, capture_id: str) -> CaptureResponse:
        """The facts are stored but have no questions: write only those."""
        started = time.monotonic()
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT p.id, p.content, p.content_type FROM extracted_points p
                WHERE p.capture_id = $1 AND p.superseded_at IS NULL
                  AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.extracted_point_id = p.id)
                ORDER BY p.created_at
                """,
                _uid(capture_id),
            )
        if not rows:
            return await self._finish(capture_id, "complete", started)
        questions = await self._write_questions(
            [Fact(content=r["content"], content_type=r["content_type"]) for r in rows],
        )
        async with self.db_pool.acquire() as conn, conn.transaction():
            stored = await self._store_questions(conn, [str(r["id"]) for r in rows], questions or [])
        return await self._finish(
            capture_id, "complete" if stored else "questions_failed", started,
            questions_count=stored,
            message=None if stored else "Writing the questions failed again. ReCall will keep trying.",
        )

    async def _finish(
        self, capture_id: str, status: str, started: float,
        facts_count: int = 0, questions_count: int = 0, message: str | None = None, **counts,
    ) -> CaptureResponse:
        """Record the outcome and, after a failure, when to try again."""
        failed = status.endswith("_failed")
        async with self.db_pool.acquire() as conn:
            attempts = await conn.fetchval("SELECT attempts FROM captures WHERE id = $1", _uid(capture_id)) or 1
            delay = RETRY_DELAYS[attempts - 1] if failed and attempts <= len(RETRY_DELAYS) else None
            await conn.execute(
                "UPDATE captures SET processing_status = $2, next_retry_at = NOW() + $3::interval WHERE id = $1",
                _uid(capture_id), status, delay,
            )
        if failed and await budget.is_used_up(budget.AI_TOKENS):
            # Not a failure of this text: try tomorrow, without using up one of its attempts.
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE captures SET attempts = GREATEST(attempts - 1, 0),
                        next_retry_at = CURRENT_DATE + INTERVAL '1 day 5 minutes'
                    WHERE id = $1
                    """,
                    _uid(capture_id),
                )
            message = "Your text is saved. Today's AI limit is reached, so ReCall will process it tomorrow."
        elif failed and delay is None:
            message = "Your text is saved, but processing it failed several times. You can retry it from History."
        if not failed:
            try:
                await embed_missing(self.db_pool, self.openai)
            except Exception as e:
                logger.warning("Search index will be completed later: %s", e)
        elapsed = int((time.monotonic() - started) * 1000)
        logger.info("Capture %s: %s, %d facts, %d questions, %d ms",
                    capture_id, status, facts_count, questions_count, elapsed)
        return CaptureResponse(
            capture_id=capture_id, facts_count=facts_count, questions_count=questions_count,
            status=status, processing_time_ms=elapsed, message=message, **counts,
        )


async def store_chunks(conn: asyncpg.Connection, capture_id: str, text: str) -> None:
    """Store the original text in searchable pieces (embeddings are added afterwards)."""
    await conn.executemany(
        "INSERT INTO capture_chunks (capture_id, chunk_index, content) VALUES ($1, $2, $3)",
        [(_uid(capture_id), i, piece) for i, piece in enumerate(split_text(text, CHUNK_CHARS))],
    )
