"""
Learning router — scheduling preferences and quality checks.
GET  /settings → target retention and personal tuning status
PUT  /settings → change the target retention
POST /tune     → fit the scheduler to your own review history
DELETE /tune   → go back to the standard scheduler
GET  /grading  → how often AI grading matches your own rating
GET  /ai-usage → AI calls, tokens, speed and failures
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core.rate_limiter import rate_limit
from services.learning_service import LearningService, NotEnoughReviews

router = APIRouter()


class LearningSettingsUpdate(BaseModel):
    desired_retention: float = Field(..., ge=0.7, le=0.97)


def _service(request: Request) -> LearningService:
    return LearningService(request.app.state.db_pool)


@router.get("/settings")
async def get_learning_settings(request: Request):
    return await _service(request).get_settings()


@router.put("/settings")
async def update_learning_settings(body: LearningSettingsUpdate, request: Request):
    service = _service(request)
    request.app.state.scheduler = await service.set_retention(body.desired_retention)
    return await service.get_settings()


@router.post("/tune", dependencies=[Depends(rate_limit(5))])
async def tune(request: Request):
    service = _service(request)
    try:
        request.app.state.scheduler = await service.tune()
    except NotEnoughReviews as e:
        raise HTTPException(status_code=409, detail=str(e))
    return await service.get_settings()


@router.delete("/tune")
async def reset_tuning(request: Request):
    service = _service(request)
    request.app.state.scheduler = await service.reset_tuning()
    return await service.get_settings()


@router.get("/grading")
async def grading(request: Request):
    return await _service(request).grading_agreement()


@router.get("/ai-usage")
async def ai_usage(request: Request, days: int = Query(30, ge=1, le=365)):
    return await _service(request).ai_usage(days)
