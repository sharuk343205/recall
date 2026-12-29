"""
Background worker — runs inside the API process, one pass a minute.

Retries failed captures, sends the daily reminder, completes the search index and,
once a night, looks for repeated or contradictory facts.
"""
import asyncio
import logging

import asyncpg

from core.embedder import embed_missing
from services.capture_service import CaptureBusy, CaptureService, store_chunks
from services.learner_memory import LearnerMemory
from services.memory_service import MemoryService
from services.notification_service import NotificationService

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 60


async def retry_captures(app) -> int:
    """Process captures whose retry time has come. Returns how many were attempted."""
    pool: asyncpg.Pool = app.state.db_pool
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id FROM captures WHERE next_retry_at <= NOW() ORDER BY next_retry_at LIMIT 5"
        )
    service = CaptureService(pool, app.state.openai, app.state.scheduler)
    for row in rows:
        try:
            await service.retry(str(row["id"]))
        except CaptureBusy:
            pass
    return len(rows)


async def index_captures(app) -> None:
    """Make captures from before raw-text search findable, and fill missing embeddings."""
    pool: asyncpg.Pool = app.state.db_pool
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, raw_text FROM captures c
            WHERE NOT EXISTS (SELECT 1 FROM capture_chunks k WHERE k.capture_id = c.id)
              AND btrim(raw_text) <> ''
            LIMIT 50
            """
        )
        for row in rows:
            async with conn.transaction():
                await store_chunks(conn, row["id"], row["raw_text"])
    await embed_missing(pool, app.state.openai)


async def nightly_tidy(app) -> None:
    """Between 02:00 and 06:00 local time, at most once per day."""
    pool: asyncpg.Pool = app.state.db_pool
    async with pool.acquire() as conn:
        claimed = await conn.fetchval(
            """
            UPDATE learning_settings SET last_tidy_at = NOW()
            WHERE EXTRACT(hour FROM LOCALTIME) BETWEEN 2 AND 5
              AND (last_tidy_at IS NULL OR last_tidy_at < CURRENT_DATE)
            RETURNING TRUE
            """
        )
    if claimed:
        found = await MemoryService(pool, app.state.openai).tidy()
        logger.info("Nightly tidy-up: %d suggestion(s)", found)


async def run(app) -> None:
    """The loop. One failing job never stops the others."""
    jobs = (
        lambda: retry_captures(app),
        lambda: index_captures(app),
        lambda: NotificationService(app.state.db_pool).send_due_reminder(),
        lambda: nightly_tidy(app),
        lambda: LearnerMemory(app.state.db_pool, app.state.openai).catch_up(),
    )
    while True:
        for job in jobs:
            try:
                await job()
            except Exception:
                logger.exception("Background job failed")
        await asyncio.sleep(INTERVAL_SECONDS)
