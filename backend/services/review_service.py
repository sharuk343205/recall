"""
Review service — due questions, answer evaluation, FSRS rating.
"""
import logging
from collections import defaultdict, deque

import asyncpg
from fsrs import Scheduler
from openai import AsyncOpenAI

from core import llm
from core.db_queries import (
    count_due_questions, get_due_questions, get_question_by_id, get_question_for_update,
    insert_review_log, update_question_fsrs_state,
)
from core.fsrs_engine import (
    card_from_db_row, card_to_db_dict, get_scheduled_days, get_state_label, recall_chance,
    review_card,
)
from models.review_models import (
    DueResponse, EvaluateRequest, EvaluateResponse, RateRequest, RateResponse, ReviewQuestion,
)
from services.learner_memory import LearnerMemory

logger = logging.getLogger(__name__)

# Failing the same card this many times means the card needs rewriting, not more reviews.
LEECH_THRESHOLD = 4

DAILY_CARDS = 10           # about five minutes at ~30 seconds a card
DAILY_NEW_CARDS = 4        # so a big capture cannot crowd out what is being forgotten


def _to_questions(rows: list[dict]) -> list[ReviewQuestion]:
    return [
        ReviewQuestion(
            question_id=str(q["id"]),
            question_text=q["question_text"],
            question_type=q["question_type"],
            mnemonic_hint=q["mnemonic_hint"],
            technique_used=q["technique_used"],
            category=q["category"],
        )
        for q in rows
    ]


def interleave(rows: list[dict]) -> list[dict]:
    """Alternate categories, keeping each category's own order. Mixing topics aids recall."""
    groups: dict[str | None, deque] = defaultdict(deque)
    for row in rows:
        groups[row["category"]].append(row)
    mixed = []
    while groups:
        for category in list(groups):
            mixed.append(groups[category].popleft())
            if not groups[category]:
                del groups[category]
    return mixed


class ReviewService:
    def __init__(self, db_pool: asyncpg.Pool, openai_client: AsyncOpenAI, scheduler: Scheduler):
        self.db_pool = db_pool
        self.openai = openai_client
        self.scheduler = scheduler
        self.learner = LearnerMemory(db_pool, openai_client)

    async def get_due(self, limit: int = 20, categories: list[str] | None = None) -> DueResponse:
        """Get questions due for review, ordered by priority."""
        questions = await get_due_questions(self.db_pool, limit, categories)
        total = await count_due_questions(self.db_pool, categories)
        return DueResponse(questions=_to_questions(questions), total_due=total)

    async def get_daily(self, limit: int = DAILY_CARDS) -> DueResponse:
        """
        The short daily session: what is closest to being forgotten, plus a few new
        cards, with topics mixed.
        """
        due = await get_due_questions(self.db_pool, 500)
        seen = [q for q in due if q["last_review"] is not None]
        new = [q for q in due if q["last_review"] is None]
        seen.sort(key=lambda q: recall_chance(self.scheduler, q))
        new_count = min(len(new), max(min(DAILY_NEW_CARDS, limit), limit - len(seen)))
        chosen = seen[:limit - new_count] + new[:new_count]
        return DueResponse(questions=_to_questions(interleave(chosen)), total_due=len(due))

    async def evaluate_answer(self, request: EvaluateRequest) -> EvaluateResponse:
        """
        Evaluate user's answer with LLM.
        Returns correct answer, score, feedback, and suggested rating.
        """
        question = await get_question_by_id(self.db_pool, request.question_id)
        if not question:
            raise ValueError(f"Question not found: {request.question_id}")

        nudge = None
        graded = True
        try:
            evaluation = await llm.evaluate_answer(
                self.openai,
                question["question_text"],
                question["answer_text"],
                request.user_answer.strip(),
                await self.learner.mixup_on(request.question_id),
            )
            if evaluation.mixup:
                await self.learner.note(request.question_id, evaluation.mixup.said, evaluation.mixup.correction)
            score, feedback, suggested = evaluation.score, evaluation.feedback, evaluation.suggested_rating
            if request.attempt == 1 and score != "correct":
                nudge = evaluation.nudge or None
            # Keep the two halves of the verdict consistent with each other.
            suggested = {"wrong": 1, "partial": 2}.get(score, max(suggested, 3))
        except Exception as e:
            logger.error(f"LLM evaluation failed for question {request.question_id}: {e}")
            graded = False
            # Fallback: simple word overlap comparison
            expected_words = set(question["answer_text"].lower().split())
            user_words = set(request.user_answer.lower().split())
            overlap = len(expected_words & user_words) / max(len(expected_words), 1)
            if overlap >= 0.8:
                score, suggested = "correct", 3
            elif overlap >= 0.3:
                score, suggested = "partial", 2
            else:
                score, suggested = "wrong", 1
            feedback = "Could not evaluate with AI. Compare with the correct answer."

        # Getting there with help is not the same as remembering it.
        if request.attempt > 1:
            suggested = min(suggested, 2)
        elif request.hint_used:
            suggested = min(suggested, 3)

        return EvaluateResponse(
            correct_answer=question["answer_text"],
            score=score,
            feedback=feedback,
            suggested_rating=suggested,
            nudge=nudge,
            graded_by_ai=graded,
        )

    async def rate(self, request: RateRequest, source: str = "text") -> RateResponse:
        """
        Apply FSRS rating: reconstruct card from DB, apply rating, persist new state.
        Uses SELECT FOR UPDATE to prevent race conditions.
        """
        async with self.db_pool.acquire() as conn, conn.transaction():
            question = await get_question_for_update(conn, request.question_id)
            if not question:
                raise ValueError(f"Question not found: {request.question_id}")

            card = card_from_db_row(question)
            updated_card, _ = review_card(self.scheduler, card, request.rating)
            new_state = card_to_db_dict(updated_card)
            await update_question_fsrs_state(conn, request.question_id, new_state)

            # The log records the state BEFORE this rating.
            await insert_review_log(
                conn,
                request.question_id,
                request.rating,
                question["state"],
                question["stability"],
                question["difficulty"],
                user_answer=request.user_answer,
                ai_feedback=request.ai_feedback,
                suggested_rating=request.suggested_rating,
                source=source,
                attempts=request.attempts,
                hint_used=request.hint_used,
            )
            if request.rating >= 3 and request.attempts == 1 and not request.hint_used:
                await self.learner.settle(conn, request.question_id)
            fail_count = await conn.fetchval(
                "SELECT COUNT(*) FROM review_logs WHERE question_id = $1 AND rating = 1",
                question["id"],
            )

        interval_days = get_scheduled_days(updated_card)
        logger.info(
            f"Rated question {request.question_id}: rating={request.rating}, "
            f"next_due={updated_card.due}, interval={interval_days:.1f}d"
        )
        return RateResponse(
            next_due=updated_card.due.isoformat(),
            interval_days=interval_days,
            state=new_state["state"],
            state_label=get_state_label(new_state["state"]),
            fail_count=fail_count,
            is_leech=request.rating == 1 and fail_count >= LEECH_THRESHOLD,
        )
