"""
Daily limits on services that cost money, so a stolen password or a runaway loop has a
known worst case. The count is kept in the database: hosts restart the app at will.
"""
import asyncio
import logging

import asyncpg

from config import settings

logger = logging.getLogger(__name__)

AI_TOKENS = "ai_tokens"
SPOKEN = "spoken_characters"

_pool: asyncpg.Pool | None = None
_writes: set[asyncio.Task] = set()


class BudgetExceeded(RuntimeError):
    """Today's limit is used up."""


def start(pool: asyncpg.Pool | None) -> None:
    """Called at startup. Without a pool nothing is counted or limited."""
    global _pool
    _pool = pool


def _limit(kind: str) -> int:
    return settings.MAX_AI_TOKENS_PER_DAY if kind == AI_TOKENS else settings.MAX_SPOKEN_CHARS_PER_DAY


async def check(kind: str) -> None:
    """Raise BudgetExceeded when today's limit is reached. A limit of 0 means none."""
    limit = _limit(kind)
    if _pool is None or not limit:
        return
    async with _pool.acquire() as conn:
        used = await conn.fetchval(
            "SELECT amount FROM daily_usage WHERE day = CURRENT_DATE AND kind = $1", kind)
    if (used or 0) >= limit:
        logger.warning("Daily limit reached: %s", kind)
        raise BudgetExceeded("Today's AI limit is reached. It starts again at midnight.")


async def is_used_up(kind: str) -> bool:
    try:
        await check(kind)
    except BudgetExceeded:
        return True
    return False


async def _write(pool: asyncpg.Pool, kind: str, amount: int) -> None:
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO daily_usage (day, kind, amount) VALUES (CURRENT_DATE, $1, $2)
                ON CONFLICT (day, kind) DO UPDATE SET amount = daily_usage.amount + EXCLUDED.amount
                """,
                kind, amount,
            )
    except Exception as e:
        logger.error("Could not count usage: %s", e)


def add(kind: str, amount: int | None) -> None:
    """Count what was just used, without making the caller wait."""
    if _pool is None or not amount:
        return
    task = asyncio.create_task(_write(_pool, kind, amount))
    _writes.add(task)
    task.add_done_callback(_writes.discard)
