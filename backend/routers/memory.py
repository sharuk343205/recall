"""
Memory router — keep stored facts free of repeats and contradictions.
GET  /suggestions               → pairs that look repeated or contradictory
POST /suggestions/{id}/resolve  → keep one fact, or both
GET  /history                   → facts that were replaced or merged
POST /facts/{id}/restore        → undo a replacement or merge
GET  /mixups                    → what the learner gets wrong, and what they fixed
POST /mixups/{id}/fixed         → mark one as understood
DELETE /mixups/{id}             → it was never a mix-up
POST /tidy                      → look for repeats and contradictions now
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core.rate_limiter import rate_limit
from services.learner_memory import LearnerMemory
from services.memory_service import MemoryService

router = APIRouter()


class ResolveRequest(BaseModel):
    keep_id: uuid.UUID | None = None  # None = keep both


def _service(request: Request) -> MemoryService:
    return MemoryService(request.app.state.db_pool, request.app.state.openai)


@router.get("/suggestions")
async def suggestions(request: Request):
    return await _service(request).list_suggestions()


@router.post("/suggestions/{suggestion_id}/resolve")
async def resolve(suggestion_id: uuid.UUID, body: ResolveRequest, request: Request):
    try:
        done = await _service(request).resolve(
            str(suggestion_id), str(body.keep_id) if body.keep_id else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not done:
        raise HTTPException(status_code=404, detail="This suggestion has already been handled")
    return {"ok": True}


@router.get("/history")
async def history(request: Request):
    return await _service(request).history()


@router.post("/facts/{fact_id}/restore")
async def restore(fact_id: uuid.UUID, request: Request):
    if not await _service(request).restore(str(fact_id)):
        raise HTTPException(status_code=404, detail="This fact is already active")
    return {"ok": True}


def _learner(request: Request) -> LearnerMemory:
    return LearnerMemory(request.app.state.db_pool, request.app.state.openai)


@router.get("/mixups")
async def mixups(request: Request):
    return await _learner(request).list_mixups()


@router.post("/mixups/{mixup_id}/fixed")
async def mixup_fixed(mixup_id: uuid.UUID, request: Request):
    if not await _learner(request).mark_fixed(mixup_id):
        raise HTTPException(status_code=404, detail="Mix-up not found")
    return {"ok": True}


@router.delete("/mixups/{mixup_id}")
async def mixup_delete(mixup_id: uuid.UUID, request: Request):
    if not await _learner(request).delete(mixup_id):
        raise HTTPException(status_code=404, detail="Mix-up not found")
    return {"ok": True}


@router.post("/tidy", dependencies=[Depends(rate_limit(3))])
async def tidy(request: Request):
    try:
        return {"suggestions": await _service(request).tidy()}
    except Exception:
        raise HTTPException(status_code=503, detail="The tidy-up could not finish. Please try again.")
