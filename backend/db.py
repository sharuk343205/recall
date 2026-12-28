"""
Database connection pool management using asyncpg.
Provides async context manager for connection lifecycle.
"""
import asyncpg
from pgvector.asyncpg import register_vector
from config import settings


async def _init_connection(conn):
    """Register pgvector type codec on each new connection."""
    await register_vector(conn)


async def create_db_pool() -> asyncpg.Pool:
    """
    Create asyncpg connection pool.
    
    Returns:
        asyncpg.Pool: Database connection pool
    """
    options = {"server_settings": {"timezone": settings.TIMEZONE}} if settings.TIMEZONE else {}
    pool = await asyncpg.create_pool(
        dsn=settings.DATABASE_URL,
        min_size=2,
        max_size=10,
        command_timeout=60,
        init=_init_connection,
        **options,
    )
    return pool


async def close_db_pool(pool: asyncpg.Pool) -> None:
    """
    Close database connection pool gracefully.
    
    Args:
        pool: Database connection pool to close
    """
    await pool.close()
