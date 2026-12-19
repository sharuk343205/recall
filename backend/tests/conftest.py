"""Shared pytest configuration."""
import pytest

from services.voice_service import VoiceSessionManager


@pytest.fixture(autouse=True)
def _no_capture_settle_delay(monkeypatch):
    """
    finish_capture waits for the speaker to stop talking before storing, which is
    correct in production but would add ~5s of real sleep to every capture test.
    Collapse the wait for unit tests; the coalescing behaviour itself is exercised
    end-to-end by e2e/measure-voice.js.
    """
    monkeypatch.setattr(VoiceSessionManager, "CAPTURE_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(VoiceSessionManager, "CAPTURE_SETTLE_MAX_SECONDS", 0.0)
