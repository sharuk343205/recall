"""
Optional cross-encoder reranking via the Cohere Rerank API.

No-op unless COHERE_API_KEY is set, so the default path stays dependency-free.
When enabled, it reorders the hybrid-retrieved candidates by query relevance
before they're trimmed to the final result count — the precision stage of a
retrieve-then-rerank pipeline. Uses httpx directly (already a dependency); no
Cohere SDK required. Failures fall back to the original order.
"""
import logging
import httpx

from config import settings

logger = logging.getLogger(__name__)

_RERANK_URL = "https://api.cohere.com/v2/rerank"


async def maybe_rerank(query: str, results: list[dict], top_n: int | None = None) -> list[dict]:
    """Rerank `results` (each a dict with a 'content' field) by relevance to `query`.

    Returns the reordered (and optionally truncated to top_n) list. If no API key
    is configured, or on any error, returns the input unchanged.
    """
    if not settings.COHERE_API_KEY or not results:
        return results

    documents = [r.get("content", "") for r in results]
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                _RERANK_URL,
                headers={"Authorization": f"Bearer {settings.COHERE_API_KEY}"},
                json={
                    "model": settings.COHERE_RERANK_MODEL,
                    "query": query,
                    "documents": documents,
                    "top_n": top_n or len(documents),
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.warning(f"Rerank failed, using original order: {e}")
        return results

    reranked: list[dict] = []
    for item in data.get("results", []):
        idx = item.get("index")
        if idx is None or idx >= len(results):
            continue
        row = dict(results[idx])
        row["rerank_score"] = item.get("relevance_score")
        reranked.append(row)

    return reranked or results
