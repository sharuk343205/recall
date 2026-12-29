"""
The voice tutor's connection to the page: ws://localhost:8000/ws/voice
Sound goes both ways as binary messages, events as JSON. The call itself is services/tutor_call.py.
"""
import asyncio
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import httpx
import websockets

from config import settings
from core.auth import WS_PROTOCOL
from services.tutor_call import TutorCall
from services.voice_service import VoiceSessionManager, UnifiedVoiceSession

logger = logging.getLogger(__name__)
router = APIRouter()

# Simple in-memory rate limiter for WS sessions
_rate_lock = asyncio.Lock()
_session_starts: dict[str, list[float]] = {}
_MAX_SESSIONS_PER_HOUR = 10
_active_sessions: dict[str, int] = {}  # ip → count of active sessions
_MAX_CONCURRENT_PER_IP = 2


async def _check_and_acquire(ip: str) -> tuple[bool, str]:
    """Atomically check rate + concurrent limits and acquire a session slot.
    Returns (allowed, reason)."""
    async with _rate_lock:
        now = time.time()
        cutoff = now - 3600
        history = _session_starts.get(ip, [])
        history = [t for t in history if t > cutoff]
        if not history:
            _session_starts.pop(ip, None)  # Evict stale IP keys
        else:
            _session_starts[ip] = history
        if len(history) >= _MAX_SESSIONS_PER_HOUR:
            return False, "rate_limited"
        if _active_sessions.get(ip, 0) >= _MAX_CONCURRENT_PER_IP:
            return False, "concurrent_limit"
        history.append(now)
        _session_starts[ip] = history
        _active_sessions[ip] = _active_sessions.get(ip, 0) + 1
        return True, ""


async def _release_session(ip: str) -> None:
    """Release a session slot."""
    async with _rate_lock:
        count = _active_sessions.get(ip, 1)
        if count <= 1:
            _active_sessions.pop(ip, None)
        else:
            _active_sessions[ip] = count - 1


@router.websocket("/voice")
async def voice_agent_websocket(websocket: WebSocket):
    """
    One voice call with the tutor.
    """
    # Check if Deepgram is enabled
    if not settings.DEEPGRAM_ENABLED or not settings.DEEPGRAM_API_KEY:
        await websocket.close(code=4001, reason="Voice agent not available")
        return

    # Accept the WebSocket connection
    offered = websocket.headers.get("sec-websocket-protocol", "")
    await websocket.accept(subprotocol=WS_PROTOCOL if WS_PROTOCOL in offered else None)

    # Atomic rate + concurrent limit check
    client_ip = websocket.client.host if websocket.client else "unknown"
    allowed, reject_reason = await _check_and_acquire(client_ip)
    if not allowed:
        msg = "Too many voice sessions. Try again later." if reject_reason == "rate_limited" else "Maximum concurrent voice sessions reached."
        await websocket.send_json({"type": "error", "message": msg, "code": reject_reason})
        await websocket.close(code=4029)
        return

    # From here on, session slot is acquired — must release in finally
    try:
        await _run_voice_session(websocket, client_ip)
    finally:
        await _release_session(client_ip)


async def _run_voice_session(
    websocket: WebSocket,
    client_ip: str,
) -> None:
    """Core voice session logic — runs inside session slot guard."""
    # Initialize unified session (no mode)
    session = UnifiedVoiceSession()
    manager = VoiceSessionManager(
        db_pool=websocket.app.state.db_pool,
        openai_client=websocket.app.state.openai,
        scheduler=websocket.app.state.scheduler,
    )

    # Check daily budget
    if not await manager.check_daily_budget():
        await websocket.send_json({
            "type": "error",
            "message": "Daily voice minute budget exceeded.",
            "code": "budget_exceeded",
        })
        await websocket.close(code=4002)
        return

    # Initialize session — loads user context for prompt injection
    try:
        await manager.init_session(session)
    except Exception as e:
        logger.error(f"Session init failed: {e}")
        await websocket.send_json({
            "type": "error",
            "message": "Failed to initialize voice session.",
            "code": "init_failed",
        })
        await websocket.close(code=4003)
        return

    async def send(event: dict) -> None:
        try:
            await websocket.send_json(event)
        except (RuntimeError, WebSocketDisconnect):
            pass  # the page is gone; from_page() ends the call

    async def send_audio(pcm: bytes) -> None:
        try:
            await websocket.send_bytes(pcm)
        except (RuntimeError, WebSocketDisconnect):
            pass

    call = TutorCall(manager, session, send, send_audio)

    async def from_page() -> None:
        """The learner's microphone, until they hang up or the page goes away."""
        try:
            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("bytes"):
                    await call.hear(msg["bytes"])
                elif msg.get("text"):
                    try:
                        data = json.loads(msg["text"])
                    except json.JSONDecodeError:
                        continue
                    if isinstance(data, dict) and data.get("type") == "end":
                        return
        finally:
            call.hang_up()

    listener = asyncio.create_task(from_page())
    failure = None
    try:
        await call.run()
    except websockets.InvalidStatus as e:
        logger.error(f"Deepgram refused the connection: {e}")
        failure = ("auth_failed", "Deepgram refused the connection. Check the Deepgram key and the credit left on it.")
    except (websockets.WebSocketException, httpx.HTTPError, OSError, TimeoutError) as e:
        logger.error(f"Voice call lost its connection: {type(e).__name__}: {e}")
        failure = ("connection_lost", "Couldn't reach the voice service. Check your internet connection.")
    except Exception as e:
        logger.error(f"Voice session error: {e}", exc_info=True)
        failure = ("internal_error", "The voice call failed. Please try again.")
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        # Saving what was said comes first, whatever ended the call.
        try:
            summary = await manager._end_session(session)
        except Exception as e:
            logger.error(f"Could not save the rest of the conversation: {e}")
            summary = {"ended": True, "duration_seconds": int(time.monotonic() - session.started_at)}
        await manager.log_session(session)
        if failure:
            await send({"type": "error", "code": failure[0], "message": failure[1]})
        else:
            await send({"type": "session_end", "summary": summary})
        try:
            await websocket.close()
        except RuntimeError:
            pass
        # The learner is not waiting for this. If it fails, the background worker tries again.
        try:
            await manager.learner.remember_call(session.session_id)
        except Exception as e:
            logger.warning(f"Could not write the memory of this call yet: {type(e).__name__}: {e}")
        logger.info(f"Voice session {session.session_id} ended after {summary['duration_seconds']}s")
