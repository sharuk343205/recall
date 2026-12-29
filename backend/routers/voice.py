"""
Voice router — TTS audio generation for voice review + voice agent status.
POST /tts    → generate speech audio from text using Deepgram.
GET  /status → check if Deepgram voice agent is available.
GET  /last-call → what the tutor remembers of the latest call.
DELETE /calls/{id} → forget what was said in a call.
"""
import asyncio
import logging
import uuid

import httpx
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from config import settings
from core import budget
from core.rate_limiter import rate_limit
from services.learner_memory import LearnerMemory

logger = logging.getLogger(__name__)
router = APIRouter()


DEEPGRAM_SPEAK_URL = "https://api.deepgram.com/v1/speak"
# Generation time grows with request length (about 25 ms per character), so long text
# is sent as short pieces in parallel. Deepgram's own limit is 2000 characters.
TTS_MAX_CHARS = 250
TTS_CONCURRENCY = 10


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=5000)


def _split_for_tts(text: str, limit: int = TTS_MAX_CHARS) -> list[str]:
    """Split text into pieces of at most `limit` chars, at a sentence or word end."""
    pieces = []
    text = text.strip()
    while len(text) > limit:
        window = text[:limit]
        cut = max(window.rfind(mark) for mark in (". ", "? ", "! ", "\n"))
        if cut <= 0:
            cut = window.rfind(" ")
        cut = cut + 1 if cut > 0 else limit
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return pieces


async def _speak(client: httpx.AsyncClient, text: str) -> bytes:
    response = await client.post(
        DEEPGRAM_SPEAK_URL,
        params={"model": settings.TTS_MODEL, "encoding": "mp3"},
        headers={"Authorization": f"Token {settings.DEEPGRAM_API_KEY}"},
        json={"text": text},
    )
    response.raise_for_status()
    return response.content


@router.post("/tts", dependencies=[Depends(rate_limit(10))])
async def text_to_speech(body: TTSRequest):
    """Generate speech with Deepgram. Returns MP3 bytes."""
    if not settings.DEEPGRAM_API_KEY:
        raise HTTPException(status_code=503, detail="Read-aloud needs DEEPGRAM_API_KEY")
    pieces = _split_for_tts(body.text)
    if not pieces:
        raise HTTPException(status_code=400, detail="Text is empty")
    await budget.check(budget.SPOKEN)
    budget.add(budget.SPOKEN, len(body.text))

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            # MP3 frames are self-contained, so the pieces can be joined directly.
            slots = asyncio.Semaphore(TTS_CONCURRENCY)

            async def speak_piece(piece: str) -> bytes:
                async with slots:
                    return await _speak(client, piece)

            audio_bytes = b"".join(await asyncio.gather(*(speak_piece(p) for p in pieces)))
    except httpx.HTTPStatusError as e:
        logger.error(f"TTS generation failed: HTTP {e.response.status_code} {e.response.text[:200]}")
        raise HTTPException(status_code=503, detail="TTS generation failed")
    except httpx.HTTPError as e:
        logger.error(f"TTS generation failed: {type(e).__name__}")
        raise HTTPException(status_code=503, detail="TTS generation failed")

    return Response(content=audio_bytes, media_type="audio/mpeg")


@router.get("/status")
async def voice_status():
    """Check if Deepgram voice agent is available."""
    if settings.DEEPGRAM_ENABLED and settings.DEEPGRAM_API_KEY:
        return {
            "available": True,
            "provider": "deepgram",
            "modes": ["capture", "review", "teach"],
        }
    return {
        "available": False,
        "provider": None,
        "modes": [],
    }


@router.get("/last-call")
async def last_call(request: Request):
    return await LearnerMemory(request.app.state.db_pool, request.app.state.openai).last_call()


@router.delete("/calls/{call_id}")
async def forget_call(call_id: uuid.UUID, request: Request):
    if not await LearnerMemory(request.app.state.db_pool, request.app.state.openai).forget_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    return {"ok": True}
