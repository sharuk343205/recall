"""
What the voice tutor can do with the learner's data: review questions, save notes, search,
reflect. The conversation itself (listening, speaking, when to cut in) is in tutor_call.py.
"""
import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from openai import AsyncOpenAI
from fsrs import Scheduler
import asyncpg

from config import settings
from core.db_queries import _REVIEW_STREAK_SQL
from models.capture_models import CaptureRequest
from models.review_models import EvaluateRequest, RateRequest
from services.capture_service import CaptureService
from services.learner_memory import LearnerMemory
from services.review_service import ReviewService
from services.knowledge_service import KnowledgeService

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Unified Voice Session dataclass
# ---------------------------------------------------------------------------

@dataclass
class UnifiedVoiceSession:
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    started_at: float = field(default_factory=time.monotonic)

    # Current active workflow (for tracking, not locking)
    active_workflow: str | None = None  # capture, review, teach, search, qa, reflection

    # Capture state
    transcript_buffer: str = ""
    explained: str = ""  # what the tutor said since the last save
    last_capture_id: str | None = None
    capture_processed: bool = False
    # When the last capture completed, used to fold follow-on speech into it.
    last_capture_at: float | None = None

    # Review state
    review_queue: list[dict] = field(default_factory=list)
    review_index: int = 0
    reviewed_count: int = 0
    review_correct: int = 0
    rated_question_ids: set = field(default_factory=set)
    review_awaiting_answer: bool = False  # True when agent asked a question, waiting for user
    review_current_question_id: str | None = None  # Track current question for auto-eval

    # The conversation, for remembering it: [who, text], and what the tutor corrected
    lines: list[list[str]] = field(default_factory=list)
    corrections: list[str] = field(default_factory=list)

    # Session stats
    session_captures: int = 0
    session_reviews: int = 0

    # Context (loaded once at start)
    user_context: dict | None = None



def _get_time_of_day() -> str:
    hour = datetime.now(ZoneInfo(settings.TIMEZONE) if settings.TIMEZONE else None).hour  # servers run on UTC
    if 5 <= hour < 12:
        return "morning"
    elif 12 <= hour < 17:
        return "afternoon"
    elif 17 <= hour < 21:
        return "evening"
    return "night"


# ---------------------------------------------------------------------------
# VoiceSessionManager
# ---------------------------------------------------------------------------

class VoiceSessionManager:
    """Runs the tutor's tools against the learner's data, and keeps the session's state."""

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        openai_client: AsyncOpenAI,
        scheduler: Scheduler,
    ):
        self.db_pool = db_pool
        self.openai = openai_client
        self.scheduler = scheduler
        self.learner = LearnerMemory(db_pool, openai_client)

    async def get_user_context(self) -> dict:
        """Fetch user's current learning context for system prompt injection."""
        try:
            async with self.db_pool.acquire() as conn:
                due_count = await conn.fetchval(
                    "SELECT COUNT(*) FROM active_questions WHERE due <= NOW()"
                ) or 0

                retention = await conn.fetchval(
                    """SELECT ROUND(AVG(CASE WHEN rating >= 3 THEN 1.0 ELSE 0.0 END) * 100, 1)
                       FROM review_logs WHERE reviewed_at >= NOW() - INTERVAL '30 days'"""
                ) or 0

                total_captures = await conn.fetchval("SELECT COUNT(*) FROM captures") or 0

                reviews_today = await conn.fetchval(
                    "SELECT COUNT(*) FROM review_logs WHERE reviewed_at::date = CURRENT_DATE"
                ) or 0

                reflected_today = await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM reflections WHERE reflected_on = CURRENT_DATE)"
                ) or False

                streak = await conn.fetchval(_REVIEW_STREAK_SQL) or 0

            return {
                "due_count": due_count,
                "streak_days": streak,
                "retention_rate": float(retention),
                "total_captures": total_captures,
                "reviews_today": reviews_today,
                "reflected_today": reflected_today,
                "time_of_day": _get_time_of_day(),
            }
        except Exception as e:
            logger.error(f"Failed to get user context: {e}")
            return {
                "due_count": 0,
                "streak_days": 0,
                "retention_rate": 0,
                "total_captures": 0,
                "reviews_today": 0,
                "reflected_today": False,
                "time_of_day": _get_time_of_day(),
            }

    async def init_session(self, session: UnifiedVoiceSession) -> None:
        """Load user context at session start. No mode-specific pre-loading."""
        session.user_context = await self.get_user_context()

    async def handle_function_call(
        self,
        session: UnifiedVoiceSession,
        function_name: str,
        params: dict[str, Any],
    ) -> str:
        """Dispatch a Deepgram FunctionCallRequest to the appropriate service."""
        try:
            result = await self._dispatch(session, function_name, params)
            return json.dumps(result)
        except Exception as e:
            logger.error(f"Function call '{function_name}' failed: {e}", exc_info=True)
            return json.dumps({"error": "Function call failed. Please try again."})

    async def _dispatch(
        self,
        session: UnifiedVoiceSession,
        fn: str,
        params: dict[str, Any],
    ) -> dict:
        """Route function calls with state-based validation."""

        if fn == "get_user_context":
            ctx = await self.get_user_context()
            session.user_context = ctx
            return ctx

        elif fn == "start_review_session":
            # Auto-detect: if there's a recent capture in this session, default to reviewing it
            # unless the LLM explicitly passes recent_only=false
            recent_only = params.get("recent_only")
            if recent_only is True:
                return await self._review_recent_capture(session)
            if recent_only is False:
                return await self._start_review_session(session, params.get("limit", 20))
            # recent_only not specified — auto-decide based on session state
            if session.last_capture_id:
                return await self._review_recent_capture(session)
            return await self._start_review_session(session, params.get("limit", 20))

        elif fn in ("get_next_question", "next_question"):
            # Skips the current question without grading it
            if not session.review_queue:
                return {"error": "No review session active. Call start_review_session first."}
            return await self._get_next_question(session)

        elif fn in ("evaluate_answer", "grade_answer"):
            if not session.review_queue:
                return {"error": "No review session active."}
            grade = self._evaluate_answer if fn == "evaluate_answer" else self._grade
            return await grade(
                params.get("question_id", ""),
                params.get("user_answer", ""),
                session,
                params.get("help_given", "none"),
            )

        elif fn == "finish_capture":
            # Block capture during active review — LLM should not offer capture mid-review
            if session.active_workflow == "review" and session.review_queue:
                logger.warning("Blocked finish_capture during active review session")
                return {
                    "error": "Cannot capture during review. You are in review mode.",
                }
            return await self._finish_capture(session, bool(params.get("include_explanation")))

        elif fn == "save_why_it_matters":
            if session.active_workflow == "review" and session.review_queue:
                return {"error": "Cannot save during review. Continue the review."}
            if not session.last_capture_id:
                return {"error": "No recent capture. Call finish_capture first."}
            return await self._save_why_it_matters(
                params.get("capture_id", ""),
                params.get("why_it_matters", ""),
            )

        elif fn == "search_knowledge":
            return await self._search_knowledge(params.get("query", ""))

        elif fn == "submit_reflection":
            return await self._submit_reflection(
                session, params.get("content", "")
            )

        elif fn == "end_session":
            return await self._end_session(session)


        elif fn == "start_focus_review":
            return await self._start_focus_review(session, params)


        else:
            logger.warning(f"Unknown function: {fn}")
            return {"error": f"Unknown function: {fn}"}

    # -- Private dispatch methods --

    async def _search_knowledge(self, query: str) -> dict:
        svc = KnowledgeService(self.db_pool, self.openai)
        result = await svc.search(query, synthesize=False)  # the tutor puts it into words
        return {
            "answer": result.get("answer", ""),
            "sources": result.get("sources", [])[:5],
            "has_answer": result.get("has_answer", False),
        }

    # Speech arriving within this long after the previous capture is treated as the
    # same thought and folded into it instead of starting a new capture.
    CAPTURE_MERGE_WINDOW_SECONDS = 120.0

    async def _finish_capture(self, session: UnifiedVoiceSession, include_explanation: bool = False) -> dict:
        """Save what was said. The words come from the transcript, never from the model's tool call."""
        text = session.transcript_buffer.strip()
        if include_explanation and session.explained.strip():
            text = f"{text}\n\nExplained by the tutor:\n{session.explained.strip()}".strip()
        if not text:
            return {"error": "Nothing was said yet that could be saved.", "facts_count": 0, "questions_count": 0}
        result = await self._store_capture(session, text)
        session.explained = ""
        return result

    async def _store_capture(self, session: UnifiedVoiceSession, text: str) -> dict:
        svc = CaptureService(self.db_pool, self.openai, self.scheduler)
        req = CaptureRequest(raw_text=text, source_type="voice")

        # The user often keeps talking while the previous capture is still being
        # processed, and the agent then calls finish_capture again the moment that
        # returns. Treat speech that arrives soon after a capture as a continuation of
        # it rather than a new one, so one spoken thought stays a single capture.
        merge_into = None
        if (
            session.last_capture_id
            and session.last_capture_at is not None
            and (time.monotonic() - session.last_capture_at) < self.CAPTURE_MERGE_WINDOW_SECONDS
        ):
            merge_into = session.last_capture_id

        taken = session.transcript_buffer
        resp = await svc.process(req, existing_capture_id=merge_into)
        # Keep whatever was said while this was being processed.
        session.transcript_buffer = session.transcript_buffer.removeprefix(taken)
        session.capture_processed = True
        session.last_capture_id = resp.capture_id or merge_into
        session.last_capture_at = time.monotonic()
        if not merge_into:
            session.session_captures += 1
        session.active_workflow = "capture"
        return {
            "capture_id": resp.capture_id,
            "facts_count": resp.facts_count,
            "questions_count": resp.questions_count,
            "already_known": resp.duplicates_count,
            "status": resp.status,
            "message": resp.message,
        }

    async def _save_why_it_matters(self, capture_id: str, why_it_matters: str) -> dict:
        if not capture_id or not why_it_matters.strip():
            return {"saved": False, "error": "Missing capture_id or why_it_matters"}
        try:
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE captures SET why_it_matters = $1 WHERE id = $2",
                    why_it_matters.strip()[:1000],
                    uuid.UUID(capture_id),
                )
            return {"saved": True}
        except Exception as e:
            logger.error(f"Failed to save why_it_matters: {e}")
            return {"saved": False, "error": "Failed to save reflection"}

    async def _start_review_session(self, session: UnifiedVoiceSession, limit: int = 20) -> dict:
        """Load due questions into the session review queue.
        If a review session is already active, return the current question instead of resetting."""
        # Don't reset an active session — return current question
        if session.review_queue and session.review_index < len(session.review_queue):
            q = session.review_queue[session.review_index]
            session.review_awaiting_answer = True
            session.review_current_question_id = q["question_id"]
            return {
                "due_count": len(session.review_queue),
                "session_already_active": True,
                "first_question": {
                    "question_id": q["question_id"],
                    "question_text": q["question_text"],
                    "question_type": q["question_type"],
                    "mnemonic_hint": q.get("mnemonic_hint"),
                    "question_number": session.review_index + 1,
                    "total_questions": len(session.review_queue),
                },
            }

        svc = ReviewService(self.db_pool, self.openai, self.scheduler)
        due_resp = await svc.get_due(limit=min(limit, 50))
        session.review_queue = [
            {
                "question_id": q.question_id,
                "question_text": q.question_text,
                "question_type": q.question_type,
                "mnemonic_hint": q.mnemonic_hint,
                "technique_used": q.technique_used,
            }
            for q in due_resp.questions
        ]
        session.review_index = 0
        session.rated_question_ids = set()
        session.active_workflow = "review"

        if not session.review_queue:
            session.active_workflow = None
            session.review_awaiting_answer = False
            session.review_current_question_id = None
            return {"due_count": 0, "message": "No reviews due right now! You could capture new content or do a focus review on a topic."}

        # Return first question automatically
        first = session.review_queue[0]
        session.review_awaiting_answer = True
        session.review_current_question_id = first["question_id"]
        total = len(session.review_queue)
        return {
            "due_count": total,
            "first_question": {
                "question_id": first["question_id"],
                "question_text": first["question_text"],
                "question_type": first["question_type"],
                "mnemonic_hint": first.get("mnemonic_hint"),
                "question_number": 1,
                "total_questions": len(session.review_queue),
            },
        }

    async def expected_answer(self, question_id: str) -> str:
        async with self.db_pool.acquire() as conn:
            return await conn.fetchval("SELECT answer_text FROM questions WHERE id = $1", uuid.UUID(question_id)) or ""

    async def recent_notes(self, limit: int = 40) -> list[str]:
        """What they learned lately, so the tutor knows them and speech recognition knows the words."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT content FROM extracted_points WHERE superseded_at IS NULL ORDER BY created_at DESC LIMIT $1",
                limit,
            )
        return [r["content"] for r in rows]

    async def _get_next_question(self, session: UnifiedVoiceSession) -> dict:
        # Always advance past the current question. A question that was not answered is
        # left ungraded: skipping says nothing about whether it is remembered, so it
        # simply stays due.
        if session.review_index < len(session.review_queue):
            session.review_index += 1

        if session.review_index >= len(session.review_queue):
            # Check if more due questions exist before declaring done
            more = await self._reload_due_questions(session)
            if more:
                q = session.review_queue[session.review_index]
                session.review_awaiting_answer = True
                session.review_current_question_id = q["question_id"]
                qnum = session.review_index + 1
                qtotal = len(session.review_queue)
                return {
                    "done": False,
                    "question_id": q["question_id"],
                    "question_text": q["question_text"],
                    "question_type": q["question_type"],
                    "mnemonic_hint": q.get("mnemonic_hint"),
                    "question_number": qnum,
                    "total_questions": qtotal,
                }
            session.active_workflow = None
            session.review_awaiting_answer = False
            session.review_current_question_id = None
            return {
                "done": True,
                "reviewed_count": session.reviewed_count,
                "correct_count": session.review_correct,
                "message": "All questions reviewed!",
            }
        q = session.review_queue[session.review_index]
        session.review_awaiting_answer = True
        session.review_current_question_id = q["question_id"]
        qnum = session.review_index + 1
        qtotal = len(session.review_queue)
        return {
            "done": False,
            "question_id": q["question_id"],
            "question_text": q["question_text"],
            "question_type": q["question_type"],
            "mnemonic_hint": q.get("mnemonic_hint"),
            "question_number": qnum,
            "total_questions": qtotal,
        }

    async def _evaluate_answer(
        self, question_id: str, user_answer: str, session: UnifiedVoiceSession, help_given: str = "none",
    ) -> dict:
        """Grade, then move on to the next question."""
        result = await self._grade(question_id, user_answer, session, help_given)
        if result.get("error"):
            return result
        following = await self._get_next_question(session)
        if following["done"]:
            return result | {k: following[k] for k in ("done", "reviewed_count", "correct_count")}
        return result | {"done": False, "next_question": {k: v for k, v in following.items() if k != "done"}}

    async def _grade(
        self, question_id: str, user_answer: str, session: UnifiedVoiceSession, help_given: str = "none",
    ) -> dict:
        """
        Grade everything the learner said to this question and schedule it.
        Called once, when the tutor is done with the question, so getting there with help
        counts for less and being told the answer counts as forgotten.
        """
        if question_id not in {q["question_id"] for q in session.review_queue}:
            return {"error": "Question not found in current review session"}
        helped, told = help_given in ("hint", "answer"), help_given == "answer"
        attempts = 2 if helped else 1

        svc = ReviewService(self.db_pool, self.openai, self.scheduler)
        resp = await svc.evaluate_answer(EvaluateRequest(
            question_id=question_id, user_answer=user_answer[:10000], attempt=attempts, hint_used=helped,
        ))
        # They repeated the answer the tutor just gave: that shows understanding, not memory.
        score = "wrong" if told else resp.score
        rating = 1 if told else max(1, min(4, resp.suggested_rating or 3))
        result: dict[str, Any] = {
            "correct_answer": resp.correct_answer, "score": score, "feedback": resp.feedback, "help_given": help_given,
        }

        if question_id not in session.rated_question_ids:
            try:
                await svc.rate(RateRequest(
                    question_id=question_id, rating=rating, user_answer=user_answer[:10000],
                    ai_feedback=resp.feedback[:5000], attempts=attempts, hint_used=helped,
                ), source="voice")
                session.rated_question_ids.add(question_id)
                session.reviewed_count += 1
                session.session_reviews += 1
                if score == "correct":
                    session.review_correct += 1
            except Exception as e:
                logger.warning(f"Auto-rate failed for {question_id}: {e}")
                result["not_saved"] = True  # it simply stays due

        return result

    async def _reload_due_questions(self, session: UnifiedVoiceSession) -> bool:
        """Check for more due questions and append them to the review queue.
        Returns True if new questions were loaded, False if none remain."""
        try:
            already_seen = {q["question_id"] for q in session.review_queue}
            svc = ReviewService(self.db_pool, self.openai, self.scheduler)
            due_resp = await svc.get_due(limit=20)
            new_questions = [
                {
                    "question_id": q.question_id,
                    "question_text": q.question_text,
                    "question_type": q.question_type,
                    "mnemonic_hint": q.mnemonic_hint,
                    "technique_used": q.technique_used,
                }
                for q in due_resp.questions
                if q.question_id not in already_seen
            ]
            if new_questions:
                session.review_queue.extend(new_questions)
                logger.info(f"Reloaded {len(new_questions)} more due questions (total queue: {len(session.review_queue)})")
                return True
            return False
        except Exception as e:
            logger.error(f"Failed to reload due questions: {e}")
            return False

    async def _review_recent_capture(self, session: UnifiedVoiceSession) -> dict:
        """Load review questions only from the most recent capture."""
        if not session.last_capture_id:
            # "Quiz me on what I just learned" makes the agent pass recent_only=true,
            # but in a fresh session there is no recent capture. Dead-ending here told
            # users "nothing to review" while their queue was full, so fall through to
            # the normal spaced-repetition queue instead.
            logger.info("No recent capture in this session; falling back to the due queue")
            return await self._start_review_session(session)

        try:
            async with self.db_pool.acquire() as conn:
                rows = await conn.fetch(
                    """SELECT q.id, q.question_text, q.question_type, q.mnemonic_hint, q.technique_used
                       FROM active_questions q
                       JOIN extracted_points ep ON q.extracted_point_id = ep.id
                       WHERE ep.capture_id = $1
                          OR ep.id IN (SELECT point_id FROM point_sources WHERE capture_id = $1)
                       ORDER BY q.created_at""",
                    uuid.UUID(session.last_capture_id),
                )
        except Exception as e:
            logger.error(f"Failed to load recent capture questions: {e}")
            return {"error": "Failed to load questions for recent capture."}

        if not rows:
            return {"due_count": 0, "message": "No questions were generated for that capture."}

        session.review_queue = [
            {
                "question_id": str(r["id"]),
                "question_text": r["question_text"],
                "question_type": r["question_type"],
                "mnemonic_hint": r["mnemonic_hint"],
                "technique_used": r["technique_used"],
            }
            for r in rows
        ]
        session.review_index = 0
        session.rated_question_ids = set()
        session.active_workflow = "review"

        first = session.review_queue[0]
        session.review_awaiting_answer = True
        session.review_current_question_id = first["question_id"]
        return {
            "due_count": len(session.review_queue),
            "source": "recent_capture",
            "first_question": {
                "question_id": first["question_id"],
                "question_text": first["question_text"],
                "question_type": first["question_type"],
                "mnemonic_hint": first.get("mnemonic_hint"),
                "question_number": 1,
                "total_questions": len(session.review_queue),
            },
        }

    async def _submit_reflection(self, session: UnifiedVoiceSession, content: str) -> dict:
        """Submit an evening reflection through the capture pipeline."""
        taken = session.transcript_buffer
        if not content.strip():
            return {"error": "Reflection content is empty"}

        svc = CaptureService(self.db_pool, self.openai, self.scheduler)
        req = CaptureRequest(
            raw_text=content,
            source_type="reflection",
        )
        resp = await svc.process(req)

        session.transcript_buffer = session.transcript_buffer.removeprefix(taken)

        # A second reflection on the same day is kept as a capture only.
        try:
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO reflections (content, capture_id) VALUES ($1, $2) "
                    "ON CONFLICT (reflected_on) DO NOTHING",
                    content.strip()[:10000],
                    uuid.UUID(resp.capture_id) if resp.capture_id else None,
                )
        except Exception as e:
            logger.warning(f"Failed to save reflection record: {e}")

        session.active_workflow = None
        return {
            "facts_count": resp.facts_count,
            "questions_count": resp.questions_count,
            "capture_id": resp.capture_id,
        }


    async def _start_focus_review(self, session: UnifiedVoiceSession, params: dict) -> dict:
        categories = params.get("categories", [])
        limit = params.get("limit", 10)
        if not categories:
            return {"error": "No categories specified."}
        svc = ReviewService(self.db_pool, self.openai, self.scheduler)
        due_resp = await svc.get_due(limit, categories)
        session.review_queue = [
            {
                "question_id": q.question_id,
                "question_text": q.question_text,
                "question_type": q.question_type,
                "mnemonic_hint": q.mnemonic_hint,
                "technique_used": q.technique_used,
            }
            for q in due_resp.questions
        ]
        session.review_index = 0
        session.rated_question_ids = set()
        session.active_workflow = "review"
        if not session.review_queue:
            session.active_workflow = None
            return {"due_count": 0, "message": "No questions due in those categories. Capture new content or pick another topic to review."}
        first = session.review_queue[0]
        session.review_awaiting_answer = True
        session.review_current_question_id = first["question_id"]
        return {
            "due_count": len(session.review_queue),
            "first_question": {
                "question_id": first["question_id"],
                "question_text": first["question_text"],
                "question_type": first["question_type"],
                "mnemonic_hint": first.get("mnemonic_hint"),
                "question_number": 1,
                "total_questions": len(session.review_queue),
            },
        }

    async def _end_session(self, session: UnifiedVoiceSession) -> dict:
        duration = int(time.monotonic() - session.started_at)

        capture_result = await self.save_leftover(session)

        summary: dict[str, Any] = {
            "ended": True,
            "duration_seconds": duration,
            "captures": session.session_captures,
            "reviews": session.session_reviews,
        }
        if session.reviewed_count > 0:
            summary["reviewed_count"] = session.reviewed_count
            summary["review_correct"] = session.review_correct
        if capture_result:
            summary["final_capture"] = capture_result
        return summary

    # Fewer words than this is "okay, bye", not something to remember.
    LEFTOVER_MIN_WORDS = 5
    # Signs that something was meant to be kept. Explaining a topic to the tutor is practice,
    # full of half-answers, and must not quietly turn into notes.
    WANTS_SAVING = re.compile(
        r"\b(learn(ed|t)|save|remember|note|write (that|this|it) down|capture|found out|discovered)\b", re.I)

    async def save_leftover(self, session: UnifiedVoiceSession) -> dict | None:
        """
        Keep what the learner wanted saved but the call ended first, whether politely or
        because the connection dropped. If it holds no facts, it is discarded again.
        """
        said = session.transcript_buffer
        if len(said.split()) < self.LEFTOVER_MIN_WORDS or not self.WANTS_SAVING.search(said):
            return None
        captures_before = session.session_captures
        result = await self._finish_capture(session)
        started_new = session.session_captures > captures_before
        if result.get("status") == "no_facts" and started_new:
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM captures WHERE id = $1", uuid.UUID(result["capture_id"]),
                )
            session.session_captures -= 1
            return None
        return result

    # -- Session management --

    async def log_session(self, session: UnifiedVoiceSession) -> None:
        """Log session to voice_sessions table for cost tracking."""
        duration = int(time.monotonic() - session.started_at)
        try:
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO voice_sessions (id, mode, duration_seconds, started_at, ended_at, transcript)
                       VALUES ($1, $2, $3, NOW() - make_interval(secs => $4), NOW(), $5)""",
                    uuid.UUID(session.session_id),
                    "unified",
                    duration,
                    float(duration),
                    json.dumps({"lines": session.lines, "corrections": session.corrections}),
                )
        except Exception as e:
            logger.error(f"Failed to log voice session: {e}")

    async def check_daily_budget(self) -> bool:
        """Check if daily voice minute budget is exceeded."""
        try:
            async with self.db_pool.acquire() as conn:
                total = await conn.fetchval(
                    """SELECT COALESCE(SUM(duration_seconds), 0)
                       FROM voice_sessions
                       WHERE started_at > NOW() - INTERVAL '24 hours'"""
                )
            return (total or 0) < settings.MAX_VOICE_MINUTES_PER_DAY * 60
        except Exception as e:
            logger.error(f"Daily budget check failed: {e}")
            return False
