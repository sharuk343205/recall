"""
Learning service — target retention, personal scheduling, and how well the AI grades.
"""
import asyncio
import json
from itertools import groupby

import asyncpg
import fsrs_rs_python
from fsrs import Scheduler

from core.fsrs_engine import build_scheduler, load_scheduler

# Below this, fitted parameters are mostly noise and the defaults do better.
MIN_REVIEWS_TO_TUNE = 400
# Agreement on fewer answers than this is not worth acting on.
MIN_ANSWERS_TO_JUDGE = 100


class NotEnoughReviews(Exception):
    pass


def weighted_kappa(pairs: list[tuple[int, int]]) -> float | None:
    """
    Cohen's kappa with quadratic weights for ratings 1-4: agreement beyond chance, where
    being one step off counts far less than three. 1 = perfect, 0 = chance.
    """
    n = len(pairs)
    if not n:
        return None
    a_counts = [sum(a == r for a, _ in pairs) for r in range(1, 5)]
    b_counts = [sum(b == r for _, b in pairs) for r in range(1, 5)]
    observed = sum((a - b) ** 2 for a, b in pairs) / n
    expected = sum(
        a_counts[i] * b_counts[j] * (i - j) ** 2 for i in range(4) for j in range(4)
    ) / n ** 2
    return None if expected == 0 else round(1 - observed / expected, 3)


def _fit(items: list) -> list[float]:
    return [round(p, 6) for p in fsrs_rs_python.FSRS(
        list(fsrs_rs_python.DEFAULT_PARAMETERS)).compute_parameters(items)]


class LearningService:
    def __init__(self, db_pool: asyncpg.Pool):
        self.db_pool = db_pool

    async def get_settings(self) -> dict:
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM learning_settings")
            reviews = await conn.fetchval("SELECT COUNT(*) FROM review_logs")
        return {
            "desired_retention": row["desired_retention"],
            "personalised": row["fsrs_parameters"] is not None,
            "tuned_at": row["tuned_at"].isoformat() if row["tuned_at"] else None,
            "tuned_on_reviews": row["tuned_on_reviews"],
            "reviews": reviews,
            "reviews_needed": MIN_REVIEWS_TO_TUNE,
        }

    async def set_retention(self, desired_retention: float) -> Scheduler:
        """Save the target retention and return the scheduler to use from now on."""
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE learning_settings SET desired_retention = $1, updated_at = NOW()",
                desired_retention,
            )
        return await load_scheduler(self.db_pool)

    async def tune(self) -> Scheduler:
        """Fit the scheduler to this person's own review history."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT question_id, rating, reviewed_at::date AS day
                FROM review_logs ORDER BY question_id, reviewed_at
                """
            )
        if len(rows) < MIN_REVIEWS_TO_TUNE:
            raise NotEnoughReviews(
                f"Personal tuning needs {MIN_REVIEWS_TO_TUNE} reviews; you have {len(rows)}."
            )
        items = []
        for _, logs in groupby(rows, key=lambda r: r["question_id"]):
            history, previous = [], None
            for log in logs:
                gap = (log["day"] - previous).days if previous else 0
                previous = log["day"]
                history.append(fsrs_rs_python.FSRSReview(log["rating"], gap))
                # Only spaced reviews say anything about forgetting.
                if gap > 0:
                    items.append(fsrs_rs_python.FSRSItem(list(history)))
        parameters = await asyncio.to_thread(_fit, items)
        build_scheduler(parameters=parameters)  # raises if any value is out of range
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE learning_settings
                SET fsrs_parameters = $1, tuned_at = NOW(), tuned_on_reviews = $2, updated_at = NOW()
                """,
                json.dumps(parameters), len(rows),
            )
        return await load_scheduler(self.db_pool)

    async def reset_tuning(self) -> Scheduler:
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE learning_settings
                SET fsrs_parameters = NULL, tuned_at = NULL, tuned_on_reviews = NULL, updated_at = NOW()
                """
            )
        return await load_scheduler(self.db_pool)

    async def grading_agreement(self) -> dict:
        """
        How often the rating the AI suggested is the one the user chose. Voice reviews
        are left out: there the suggestion is applied without asking.
        """
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT suggested_rating, rating FROM review_logs
                WHERE suggested_rating IS NOT NULL AND source = 'text'
                ORDER BY reviewed_at DESC LIMIT 500
                """
            )
            disagreements = await conn.fetch(
                """
                SELECT q.id, q.question_text, q.answer_text, l.user_answer, l.suggested_rating, l.rating
                FROM review_logs l JOIN questions q ON q.id = l.question_id
                WHERE l.suggested_rating IS NOT NULL AND l.source = 'text'
                  AND l.suggested_rating <> l.rating
                ORDER BY ABS(l.suggested_rating - l.rating) DESC, l.reviewed_at DESC LIMIT 10
                """
            )
        pairs = [(r["suggested_rating"], r["rating"]) for r in rows]
        n = len(pairs)
        return {
            "answers": n,
            "answers_needed": MIN_ANSWERS_TO_JUDGE,
            "exact_match": round(sum(a == b for a, b in pairs) / n, 3) if n else None,
            "pass_fail_match": round(sum((a > 1) == (b > 1) for a, b in pairs) / n, 3) if n else None,
            "too_strict": sum(a < b for a, b in pairs),
            "too_generous": sum(a > b for a, b in pairs),
            "kappa": weighted_kappa(pairs),
            "disagreements": [{**dict(r), "id": str(r["id"])} for r in disagreements],
        }

    async def ai_usage(self, days: int = 30) -> dict:
        """AI calls by purpose: volume, tokens, speed and failures."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT purpose, model, COUNT(*) AS calls,
                       COUNT(error) AS failures,
                       COALESCE(SUM(input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens,
                       ROUND(AVG(latency_ms))::int AS avg_ms
                FROM llm_calls WHERE created_at > NOW() - make_interval(days => $1)
                GROUP BY purpose, model ORDER BY calls DESC
                """,
                days,
            )
        return {"days": days, "by_purpose": [dict(r) for r in rows]}
