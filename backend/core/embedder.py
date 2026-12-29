"""Embedding functions using OpenAI text-embedding-3-small."""
import logging

import asyncpg
from openai import AsyncOpenAI

from config import settings
from core import budget

logger = logging.getLogger(__name__)


async def embed_text(client: AsyncOpenAI, text: str) -> list[float]:
    """Embed a single text string. Returns list of floats."""
    return (await embed_texts(client, [text]))[0]


async def embed_texts(client: AsyncOpenAI, texts: list[str]) -> list[list[float]]:
    """Embed multiple texts in one API call (batch). Returns list of embeddings in input order."""
    if not texts:
        return []
    await budget.check(budget.AI_TOKENS)
    response = await client.embeddings.create(
        model=settings.EMBEDDING_MODEL,
        input=texts,
    )
    budget.add(budget.AI_TOKENS, response.usage.total_tokens)
    sorted_data = sorted(response.data, key=lambda x: x.index)
    return [item.embedding for item in sorted_data]


async def embed_missing(pool: asyncpg.Pool, client: AsyncOpenAI, limit: int = 64) -> int:
    """
    Fill in embeddings that are absent because the AI service was down (or the row
    predates them). Returns how many rows were filled.
    """
    filled = 0
    for table in ("extracted_points", "capture_chunks"):
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT id, content FROM {table} WHERE embedding IS NULL ORDER BY created_at LIMIT $1",
                limit,
            )
        if not rows:
            continue
        vectors = await embed_texts(client, [r["content"] for r in rows])
        async with pool.acquire() as conn:
            await conn.executemany(
                f"UPDATE {table} SET embedding = $2 WHERE id = $1",
                [(r["id"], v) for r, v in zip(rows, vectors)],
            )
        filled += len(rows)
    return filled
