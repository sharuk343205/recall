"""
Apply database migrations: every migrations/NNNN_*.sql not yet recorded, in order.

    python migrate.py            # apply
    python migrate.py --status   # show what is applied

The API also runs this on startup, so a fresh clone needs no manual step.
"""
import asyncio
import logging
import sys
from pathlib import Path

import asyncpg

from config import settings

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_LOCK_ID = 7_265_001  # arbitrary; stops two processes migrating at once


async def _applied(conn: asyncpg.Connection) -> set[str]:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            name TEXT PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    return {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}


async def run_migrations(dsn: str | None = None) -> list[str]:
    """Apply pending migrations, each in its own transaction. Returns the names applied."""
    conn = await asyncpg.connect(dsn or settings.DATABASE_URL)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", _LOCK_ID)
        done = await _applied(conn)
        applied = []
        for path in sorted(MIGRATIONS_DIR.glob("[0-9]*.sql")):
            if path.name in done:
                continue
            async with conn.transaction():
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", path.name)
            logger.info("Applied migration %s", path.name)
            applied.append(path.name)
        return applied
    finally:
        await conn.close()  # also releases the lock


async def _status() -> None:
    conn = await asyncpg.connect(settings.DATABASE_URL)
    try:
        done = await _applied(conn)
    finally:
        await conn.close()
    for path in sorted(MIGRATIONS_DIR.glob("[0-9]*.sql")):
        print(f"{'applied' if path.name in done else 'PENDING'}  {path.name}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if "--status" in sys.argv:
        asyncio.run(_status())
    else:
        names = asyncio.run(run_migrations())
        print(f"Applied {len(names)} migration(s)." if names else "Database is up to date.")
