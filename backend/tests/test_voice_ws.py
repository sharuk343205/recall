"""
Integration tests for the voice WebSocket endpoint — rate limiting,
session management, and mock Deepgram connection flow.
"""
import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import os
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("OPENAI_API_KEY", "sk-test-key")
os.environ.setdefault("DEEPGRAM_API_KEY", "test-deepgram-key")
os.environ.setdefault("DEEPGRAM_ENABLED", "true")

from routers.voice_ws import (
    _check_and_acquire,
    _release_session,
    _rate_lock,
    _session_starts,
    _active_sessions,
    _MAX_SESSIONS_PER_HOUR,
    _MAX_CONCURRENT_PER_IP,
)


@pytest.fixture(autouse=True)
async def clear_rate_limits():
    """Reset rate limiter state before each test."""
    async with _rate_lock:
        _session_starts.clear()
        _active_sessions.clear()
    yield
    async with _rate_lock:
        _session_starts.clear()
        _active_sessions.clear()


# =========================================================================
# 1. Rate Limiting Tests
# =========================================================================

class TestRateLimiting:
    """Verify atomic rate + concurrent limit enforcement."""

    @pytest.mark.asyncio
    async def test_first_session_allowed(self):
        allowed, reason = await _check_and_acquire("192.168.1.1")
        assert allowed is True
        assert reason == ""
        await _release_session("192.168.1.1")

    @pytest.mark.asyncio
    async def test_concurrent_limit_enforced(self):
        """Two sessions allowed, third rejected."""
        a1, _ = await _check_and_acquire("10.0.0.1")
        a2, _ = await _check_and_acquire("10.0.0.1")
        a3, reason = await _check_and_acquire("10.0.0.1")

        assert a1 is True
        assert a2 is True
        assert a3 is False
        assert reason == "concurrent_limit"

        await _release_session("10.0.0.1")
        await _release_session("10.0.0.1")

    @pytest.mark.asyncio
    async def test_release_allows_new_session(self):
        """After releasing, a new session should be allowed."""
        await _check_and_acquire("10.0.0.2")
        await _check_and_acquire("10.0.0.2")
        # At limit
        a3, _ = await _check_and_acquire("10.0.0.2")
        assert a3 is False

        # Release one
        await _release_session("10.0.0.2")

        # Should be allowed now
        a4, _ = await _check_and_acquire("10.0.0.2")
        assert a4 is True

        await _release_session("10.0.0.2")
        await _release_session("10.0.0.2")

    @pytest.mark.asyncio
    async def test_hourly_rate_limit(self):
        """After MAX_SESSIONS_PER_HOUR, further sessions rejected."""
        ip = "10.0.0.3"
        for i in range(_MAX_SESSIONS_PER_HOUR):
            allowed, _ = await _check_and_acquire(ip)
            assert allowed is True
            await _release_session(ip)  # Release concurrent slot

        # Next one should be rate limited
        allowed, reason = await _check_and_acquire(ip)
        assert allowed is False
        assert reason == "rate_limited"

    @pytest.mark.asyncio
    async def test_different_ips_independent(self):
        """Rate limits are per-IP."""
        a1, _ = await _check_and_acquire("1.1.1.1")
        a2, _ = await _check_and_acquire("2.2.2.2")
        assert a1 is True
        assert a2 is True
        await _release_session("1.1.1.1")
        await _release_session("2.2.2.2")

    @pytest.mark.asyncio
    async def test_stale_ip_evicted(self):
        """IPs with only expired timestamps should be cleaned up."""
        async with _rate_lock:
            _session_starts["old.ip"] = [time.time() - 7200]  # 2 hours ago

        # Trigger cleanup via check_and_acquire
        await _check_and_acquire("old.ip")
        async with _rate_lock:
            # Old timestamps should have been pruned, and since
            # the only entry was stale, key should be re-added with new timestamp
            assert "old.ip" in _session_starts  # Re-added with new timestamp
            assert all(t > time.time() - 3600 for t in _session_starts["old.ip"])

        await _release_session("old.ip")

    @pytest.mark.asyncio
    async def test_concurrent_acquire_is_atomic(self):
        """Multiple concurrent acquires should not race past the limit."""
        ip = "race.test"
        results = await asyncio.gather(
            _check_and_acquire(ip),
            _check_and_acquire(ip),
            _check_and_acquire(ip),
            _check_and_acquire(ip),
        )
        allowed_count = sum(1 for allowed, _ in results if allowed)
        assert allowed_count == _MAX_CONCURRENT_PER_IP  # Exactly 2

        # Cleanup
        for _ in range(allowed_count):
            await _release_session(ip)


# =========================================================================
# 2. Mode Validation Tests
# =========================================================================


# =========================================================================
# 3. Transcript Buffer Cap Tests
# =========================================================================


# =========================================================================
# 4. FunctionCallRequest/Response Format Tests
# =========================================================================


# =========================================================================
# 5. Connection Handshake Tests
# =========================================================================


# =========================================================================
# 6. Session Lifecycle Tests
# =========================================================================

class TestSessionLifecycle:
    """Test session creation and state initialization."""

    def test_session_defaults(self):
        from services.voice_service import UnifiedVoiceSession
        session = UnifiedVoiceSession()
        assert session.transcript_buffer == ""
        assert session.review_queue == []
        assert session.review_index == 0
        assert session.reviewed_count == 0
        assert session.rated_question_ids == set()
        assert session.capture_processed is False

    def test_session_id_is_valid_uuid(self):
        from services.voice_service import UnifiedVoiceSession
        import uuid
        session = UnifiedVoiceSession()
        parsed = uuid.UUID(session.session_id)
        assert str(parsed) == session.session_id
