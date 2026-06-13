"""Knowledge search service — hybrid (vector + keyword) retrieval + RAG synthesis."""
import logging
from openai import AsyncOpenAI
import asyncpg

from core.embedder import embed_text
from core.db_queries import search_similar_points, search_points_hybrid
from core.reranker import maybe_rerank
from core import llm
from config import settings

logger = logging.getLogger(__name__)


class KnowledgeService:
    def __init__(self, db_pool: asyncpg.Pool, openai_client: AsyncOpenAI):
        self.db_pool = db_pool
        self.openai = openai_client

    async def search(
        self,
        query: str,
        limit: int | None = None,
        min_similarity: float | None = None,
    ) -> dict:
        limit = limit if limit is not None else settings.SEARCH_DEFAULT_LIMIT
        min_similarity = min_similarity if min_similarity is not None else settings.SEARCH_MIN_SIMILARITY

        # 1. Embed query
        query_embedding = await embed_text(self.openai, query)

        # 2. Retrieve. Hybrid (vector + keyword via RRF) by default; pull a wider
        #    candidate pool when a reranker is configured, then trim after reranking.
        results = await self._retrieve(query, query_embedding, limit, min_similarity)

        # 2b. Optional rerank (no-op unless COHERE_API_KEY is set), then trim to limit.
        results = await maybe_rerank(query, results, top_n=limit)
        results = results[:limit]

        # 3. No results
        if not results:
            return {
                "answer": "I don't have any information about that topic in your knowledge base.",
                "sources": [],
                "has_answer": False,
            }

        # 4. Build context
        context, sources = _build_context(results)

        # 5. LLM synthesis (fallback to raw results on failure)
        try:
            llm_response = await llm.synthesize_answer(self.openai, query, context)
        except Exception as e:
            logger.error(f"LLM synthesis failed: {e}")
            return {
                "answer": "I found relevant information but couldn't synthesize an answer. See the sources below.",
                "sources": sources,
                "has_answer": True,
            }

        return {
            "answer": llm_response["answer"],
            "sources": sources,
            "has_answer": llm_response["has_answer"],
        }

    async def _retrieve(
        self,
        query: str,
        query_embedding: list[float],
        limit: int,
        min_similarity: float,
    ) -> list[dict]:
        """Hybrid retrieval with a vector-only fallback.

        Falls back to pure vector search if hybrid isn't enabled, or if the `fts`
        column hasn't been migrated yet (so an un-migrated DB still works)."""
        if settings.SEARCH_HYBRID:
            # Pull a wider pool when reranking so the reranker has candidates to sort.
            fetch = settings.SEARCH_CANDIDATE_POOL if settings.COHERE_API_KEY else limit
            try:
                return await search_points_hybrid(
                    self.db_pool, query_embedding, query,
                    fetch=fetch,
                    candidate_pool=settings.SEARCH_CANDIDATE_POOL,
                    rrf_k=settings.SEARCH_RRF_K,
                )
            except asyncpg.UndefinedColumnError:
                logger.warning(
                    "extracted_points.fts missing — falling back to vector-only search. "
                    "Run migration_add_fts.py (or apply schema.sql) to enable hybrid search."
                )

        return await search_similar_points(
            self.db_pool, query_embedding,
            limit=limit, min_similarity=min_similarity,
        )


def _build_context(
    results: list[dict],
    max_tokens: int | None = None,
) -> tuple[str, list[dict]]:
    """Format search results into numbered context for LLM + build source list."""
    max_tokens = max_tokens or settings.SEARCH_MAX_CONTEXT_TOKENS
    context_parts = []
    sources = []
    estimated_tokens = 0

    for i, result in enumerate(results, 1):
        entry = (
            f"[{i}] ({result['content_type']}, "
            f"captured {result['capture_created_at'].strftime('%Y-%m-%d')}): "
            f"{result['content']}"
        )
        entry_tokens = len(entry) // 4

        if estimated_tokens + entry_tokens > max_tokens:
            break

        sim = result.get("similarity")
        context_parts.append(entry)
        sources.append({
            "index": i,
            "capture_id": str(result["capture_id"]),
            "content": result["content"],
            "content_type": result["content_type"],
            "similarity": round(float(sim), 3) if sim is not None else 0.0,
            "captured_at": result["capture_created_at"].isoformat(),
        })
        estimated_tokens += entry_tokens

    return "\n".join(context_parts), sources
