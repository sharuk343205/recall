"""
Unit tests for VoiceSessionManager — function dispatch, state management, config generation.
Uses mocks for DB/OpenAI/Scheduler. No real Deepgram connection.
"""
import asyncio
import json
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Must set env vars before importing config
import os
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("OPENAI_API_KEY", "sk-test-key")

from services.voice_service import (
    UnifiedVoiceSession,
    VoiceSessionManager,
    UNIFIED_FUNCTIONS,
)


@pytest.fixture
def mock_pool():
    pool = MagicMock()
    conn = AsyncMock()
    acm = AsyncMock()
    acm.__aenter__ = AsyncMock(return_value=conn)
    acm.__aexit__ = AsyncMock(return_value=False)
    pool.acquire.return_value = acm
    pool._conn = conn  # expose for tests that need it
    return pool


@pytest.fixture
def mock_openai():
    return AsyncMock()


@pytest.fixture
def mock_scheduler():
    return MagicMock()


@pytest.fixture
def manager(mock_pool, mock_openai, mock_scheduler):
    return VoiceSessionManager(mock_pool, mock_openai, mock_scheduler)


# =========================================================================
# 1. Settings Configuration Tests
# =========================================================================

class TestBuildSettingsConfig:
    """Verify Deepgram Settings message matches API spec."""

    def test_settings_type_is_correct(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        assert config["type"] == "Settings"

    def test_audio_input_format(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        assert config["audio"]["input"]["encoding"] == "linear16"
        assert config["audio"]["input"]["sample_rate"] == 16000

    def test_audio_output_format(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        assert config["audio"]["output"]["encoding"] == "linear16"
        assert config["audio"]["output"]["sample_rate"] == 24000
        assert config["audio"]["output"]["container"] == "none"

    def test_listen_provider_nested(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        listen = config["agent"]["listen"]
        assert "provider" in listen
        assert listen["provider"]["type"] == "deepgram"
        assert "model" in listen["provider"]
        assert "keyterms" in listen["provider"]

    def test_think_provider_nested(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        think = config["agent"]["think"]
        assert think["provider"]["type"] == "open_ai"
        assert "model" in think["provider"]
        # Current OpenAI models reject a custom temperature here, which kills the session
        assert "temperature" not in think["provider"]
        # ...and reject function tools unless reasoning is off
        assert think["provider"]["reasoning_mode"] == "none"
        # Should use "prompt" not "instructions"
        assert "prompt" in think
        assert "instructions" not in think
        # max_tokens should NOT be in provider (Deepgram doesn't support it)
        assert "max_tokens" not in think["provider"]

    def test_speak_provider_nested(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        speak = config["agent"]["speak"]
        assert "provider" in speak
        assert speak["provider"]["type"] == "deepgram"
        assert "model" in speak["provider"]

    def test_core_functions_always_included(self, manager):
        # The unified session exposes one function set rather than a per-mode subset.
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        fn_names = {f["name"] for f in config["agent"]["think"]["functions"]}
        assert "search_knowledge" in fn_names
        assert "end_session" in fn_names

    def test_capture_mode_has_finish_capture(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        fn_names = {f["name"] for f in config["agent"]["think"]["functions"]}
        assert "finish_capture" in fn_names
        assert "save_why_it_matters" in fn_names

    def test_review_functions_exposed(self, manager):
        session = UnifiedVoiceSession()
        config = manager.build_settings_config(session)
        fn_names = {f["name"] for f in config["agent"]["think"]["functions"]}
        # "rate_question" is gone — evaluate_answer auto-rates via FSRS.
        assert "next_question" in fn_names
        assert "evaluate_answer" in fn_names
        assert "start_review_session" in fn_names

    @pytest.mark.skip(
        reason="teach-by-voice was dropped from the unified agent; teaching is HTTP-only "
               "via /api/teach — see UNIFIED_FUNCTIONS"
    )
    def test_teach_mode_has_teach_functions(self):
        pass


# =========================================================================
# 2. Function Whitelist Tests
# =========================================================================

class TestFunctionWhitelist:
    """
    Function calls are gated by session STATE, not by mode. A fresh unified session
    has no review queue and an empty transcript, so review/capture calls must be
    refused until the relevant workflow has been started.
    """

    @pytest.mark.asyncio
    async def test_next_question_rejected_without_active_review(self, manager):
        session = UnifiedVoiceSession()
        result = json.loads(await manager.handle_function_call(session, "get_next_question", {}))
        assert "error" in result

    @pytest.mark.asyncio
    async def test_finish_capture_rejected_without_transcript(self, manager):
        session = UnifiedVoiceSession()
        result = json.loads(await manager.handle_function_call(session, "finish_capture", {}))
        assert "error" in result

    @pytest.mark.asyncio
    async def test_rate_question_rejected_without_active_review(self, manager):
        session = UnifiedVoiceSession()
        result = json.loads(await manager.handle_function_call(session, "rate_question", {}))
        assert "error" in result

    @pytest.mark.asyncio
    async def test_unknown_function_rejected(self, manager):
        session = UnifiedVoiceSession()
        result = json.loads(await manager.handle_function_call(session, "hack_system", {}))
        assert "error" in result

    def test_core_functions_always_exposed(self):
        names = {f["name"] for f in UNIFIED_FUNCTIONS}
        assert "search_knowledge" in names
        assert "end_session" in names


# =========================================================================
# 3. Review Flow Tests (get_next_question, evaluate, rate)
# =========================================================================

class TestReviewFlow:
    """Test the review state machine: get → evaluate → rate → advance."""

    def _make_review_session(self) -> UnifiedVoiceSession:
        session = UnifiedVoiceSession()
        session.review_queue = [
            {"question_id": "00000000-0000-0000-0000-000000000001", "question_text": "What is X?", "question_type": "recall", "mnemonic_hint": None, "technique_used": None},
            {"question_id": "00000000-0000-0000-0000-000000000002", "question_text": "What is Y?", "question_type": "recall", "mnemonic_hint": None, "technique_used": None},
            {"question_id": "00000000-0000-0000-0000-000000000003", "question_text": "What is Z?", "question_type": "recall", "mnemonic_hint": None, "technique_used": None},
        ]
        session.review_index = 0
        return session

    # Rating is no longer a separate _rate_question call the agent makes; evaluating an
    # answer auto-rates it via FSRS and advances. These drive _evaluate_answer instead,
    # with ReviewService patched so no LLM or DB is touched.
    @staticmethod
    def _patch_review_service(score="correct", suggested_rating=3):
        patcher = patch("services.voice_service.ReviewService")
        MockRS = patcher.start()
        mock_svc = MockRS.return_value
        mock_svc.evaluate_answer = AsyncMock(return_value=MagicMock(
            score=score,
            suggested_rating=suggested_rating,
            correct_answer="X is X.",
            feedback="Good.",
        ))
        mock_svc.rate = AsyncMock(return_value=MagicMock(
            next_due="2026-04-20T00:00:00Z", interval_days=2, state_label="learning",
        ))
        return patcher, mock_svc

    @pytest.mark.asyncio
    async def test_get_next_question_skips_and_advances(self, manager):
        """
        next_question is the skip escape hatch: it leaves the question the user is on
        unrated and moves to the following one, so from index 0 it yields question 2.
        """
        session = self._make_review_session()
        result = await manager._get_next_question(session)
        assert result["done"] is False
        assert result["question_id"] == "00000000-0000-0000-0000-000000000002"
        assert result["total_questions"] == 3
        assert session.review_index == 1

    @pytest.mark.asyncio
    async def test_evaluate_advances_index_and_records_rating(self, manager):
        session = self._make_review_session()
        patcher, _ = self._patch_review_service()
        try:
            result = await manager._evaluate_answer(
                "00000000-0000-0000-0000-000000000001", "an answer", session)
        finally:
            patcher.stop()
        assert "error" not in result
        assert session.review_index == 1
        assert "00000000-0000-0000-0000-000000000001" in session.rated_question_ids

    @pytest.mark.asyncio
    async def test_already_rated_question_not_rated_twice(self, manager):
        session = self._make_review_session()
        session.rated_question_ids.add("00000000-0000-0000-0000-000000000001")
        patcher, mock_svc = self._patch_review_service()
        try:
            await manager._evaluate_answer(
                "00000000-0000-0000-0000-000000000001", "an answer", session)
        finally:
            patcher.stop()
        mock_svc.rate.assert_not_called()

    @pytest.mark.asyncio
    async def test_invalid_question_id_rejected_evaluate(self, manager):
        session = self._make_review_session()
        result = await manager._evaluate_answer("nonexistent", "my answer", session)
        assert "error" in result
        assert "not found" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_all_reviewed_returns_done(self, manager):
        session = self._make_review_session()
        session.review_index = 3  # Past end
        result = await manager._get_next_question(session)
        assert result["done"] is True

    @pytest.mark.asyncio
    async def test_missing_rating_defaults_to_three(self, manager):
        """AnswerEvaluation constrains suggested_rating to 1..4, so the only value the
        clamp has to cope with in practice is a missing one."""
        session = self._make_review_session()
        patcher, mock_svc = self._patch_review_service(suggested_rating=None)
        try:
            await manager._evaluate_answer(
                "00000000-0000-0000-0000-000000000001", "an answer", session)
        finally:
            patcher.stop()
        assert mock_svc.rate.call_args[0][0].rating == 3

    @pytest.mark.asyncio
    async def test_rating_stays_in_fsrs_range(self, manager):
        session = self._make_review_session()
        patcher, mock_svc = self._patch_review_service(suggested_rating=99)
        try:
            await manager._evaluate_answer(
                "00000000-0000-0000-0000-000000000001", "an answer", session)
        finally:
            patcher.stop()
        assert mock_svc.rate.call_args[0][0].rating == 4


# =========================================================================
# 4. Capture Flow Tests
# =========================================================================

class TestCaptureFlow:
    """Test capture mode: transcript accumulation, finish, double-processing guard."""

    @pytest.mark.asyncio
    async def test_finish_capture_clears_buffer(self, manager):
        session = UnifiedVoiceSession()
        session.transcript_buffer = "The mitochondria is the powerhouse of the cell"

        with patch("services.voice_service.CaptureService") as MockCaptureSvc:
            mock_svc = MockCaptureSvc.return_value
            mock_svc.process = AsyncMock(return_value=MagicMock(
                capture_id="abc-123",
                facts_count=3,
                questions_count=2,
                status="processed",
            ))
            result = await manager._finish_capture(session, "explicit transcript")
            assert result["facts_count"] == 3
            assert session.transcript_buffer == ""
            assert session.capture_processed is True

    @pytest.mark.asyncio
    async def test_end_session_skips_if_already_captured(self, manager):
        session = UnifiedVoiceSession()
        session.transcript_buffer = "leftover text"
        session.capture_processed = True

        result = await manager._end_session(session)
        assert result["ended"] is True
        assert "final_capture" not in result  # Should NOT re-process

    @pytest.mark.asyncio
    async def test_end_session_processes_remaining_transcript(self, manager):
        session = UnifiedVoiceSession()
        session.transcript_buffer = "unprocessed text about how mitochondria work"
        session.capture_processed = False

        with patch("services.voice_service.CaptureService") as MockCaptureSvc:
            mock_svc = MockCaptureSvc.return_value
            mock_svc.process = AsyncMock(return_value=MagicMock(
                capture_id="xyz-456",
                facts_count=1,
                questions_count=1,
                status="processed",
            ))
            result = await manager._end_session(session)
            assert result["ended"] is True
            assert result["final_capture"]["facts_count"] == 1

    @pytest.mark.asyncio
    async def test_finish_capture_empty_transcript(self, manager):
        session = UnifiedVoiceSession()
        session.transcript_buffer = ""
        result = await manager._finish_capture(session, "")
        assert "error" in result
        assert result["facts_count"] == 0


# =========================================================================
# 5. Session Duration Tests
# =========================================================================

class TestSessionDuration:
    """Verify time.monotonic is used consistently."""

    def test_session_started_at_uses_monotonic(self):
        before = time.monotonic()
        session = UnifiedVoiceSession()
        after = time.monotonic()
        assert before <= session.started_at <= after

    @pytest.mark.asyncio
    async def test_end_session_duration_uses_monotonic(self, manager):
        session = UnifiedVoiceSession()
        session.started_at = time.monotonic() - 120  # 2 minutes ago

        result = await manager._end_session(session)
        # Duration should be ~120 seconds, definitely not negative or huge
        assert 118 <= result["duration_seconds"] <= 125


# =========================================================================
# 6. Teach Mode Tests
# =========================================================================

@pytest.mark.skip(
    reason="teach-by-voice was dropped from the unified agent; _get_current_teach_chunk "
           "no longer exists. Teaching is covered by the /api/teach HTTP endpoints."
)
class TestTeachMode:
    def test_get_chunk_no_session(self):
        pass


# =========================================================================
# 7. Error Sanitization Tests
# =========================================================================

class TestErrorSanitization:
    """Verify no raw exceptions leak to clients."""

    @pytest.mark.asyncio
    async def test_handle_function_call_sanitizes_errors(self, manager):
        session = UnifiedVoiceSession()
        # search_knowledge will raise because mock pool isn't fully set up
        with patch.object(manager, "_dispatch", side_effect=RuntimeError("DB connection refused: password=xxx")):
            result = json.loads(await manager.handle_function_call(session, "search_knowledge", {"query": "test"}))
            assert "error" in result
            # Must NOT contain the raw exception with password
            assert "password" not in result["error"]
            assert "DB connection" not in result["error"]
            assert result["error"] == "Function call failed. Please try again."

    @pytest.mark.asyncio
    async def test_save_why_it_matters_sanitizes_error(self, manager):
        # Invalid UUID should trigger exception
        result = await manager._save_why_it_matters("not-a-uuid", "important")
        assert result["saved"] is False
        # Should NOT contain "badly formed hexadecimal UUID string"
        assert "badly formed" not in result.get("error", "")
        assert result["error"] == "Failed to save reflection"


# =========================================================================
# 8. Daily Budget Tests
# =========================================================================

class TestDailyBudget:
    @pytest.mark.asyncio
    async def test_budget_fails_closed_on_db_error(self, manager):
        """If DB query fails, budget check should DENY (return False)."""
        manager.db_pool.acquire.side_effect = Exception("Connection refused")
        result = await manager.check_daily_budget()
        assert result is False  # Fail closed

    @pytest.mark.asyncio
    async def test_budget_under_limit_returns_true(self, manager, mock_pool):
        mock_pool._conn.fetchval = AsyncMock(return_value=100)  # 100 seconds used today
        result = await manager.check_daily_budget()
        assert result is True

    @pytest.mark.asyncio
    async def test_budget_over_limit_returns_false(self, manager, mock_pool):
        # 60 min * 60 sec = 3600 seconds, return more than that
        mock_pool._conn.fetchval = AsyncMock(return_value=4000)
        result = await manager.check_daily_budget()
        assert result is False
