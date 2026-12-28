"""Method of Loci endpoints - memory palace walkthroughs."""
from fastapi import APIRouter, Request, HTTPException, Depends, Query
import logging
import uuid

from models.loci_models import (
    LociCreateRequest,
    LociCreateResponse,
    LociRecallRequest,
    LociRecallResponse,
    LociListItem,
)
from services.loci_service import LociService
from core.rate_limiter import rate_limit

logger = logging.getLogger(__name__)
router = APIRouter()


def get_loci_service(request: Request) -> LociService:
    """Dependency injection for LociService."""
    return LociService(
        request.app.state.db_pool,
        request.app.state.openai,
        request.app.state.scheduler,
    )


@router.post("/create", response_model=LociCreateResponse, dependencies=[Depends(rate_limit(10, 3600))])  # 10 per hour
async def create_loci_session(
    data: LociCreateRequest,
    service: LociService = Depends(get_loci_service),
):
    """Create a new memory palace walkthrough."""
    try:
        return await service.create(data)
    except ValueError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to create loci session: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to generate memory palace",
        )


@router.get("/{session_id}", response_model=LociCreateResponse)
async def get_loci_session(
    session_id: uuid.UUID,
    service: LociService = Depends(get_loci_service),
):
    """Get a loci session by ID."""
    session = await service.get(str(session_id))
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@router.post("/{session_id}/reviews")
async def add_loci_to_reviews(
    session_id: uuid.UUID,
    service: LociService = Depends(get_loci_service),
):
    """Create review questions for a palace that has none yet."""
    capture_id = await service.add_to_reviews(str(session_id))
    if not capture_id:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"capture_id": capture_id}


@router.delete("/{session_id}")
async def delete_loci_session(
    session_id: uuid.UUID,
    service: LociService = Depends(get_loci_service),
):
    """Delete a palace and its review questions."""
    if not await service.delete(str(session_id)):
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True}


@router.post("/{session_id}/recall", response_model=LociRecallResponse, dependencies=[Depends(rate_limit(30, 3600))])  # 30 per hour
async def submit_loci_recall(
    session_id: uuid.UUID,
    data: LociRecallRequest,
    service: LociService = Depends(get_loci_service),
):
    """Submit a recall attempt and get evaluation."""
    try:
        return await service.recall(str(session_id), data)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to evaluate recall: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to evaluate recall",
        )


@router.get("/", response_model=list[LociListItem])
async def list_loci_sessions(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    service: LociService = Depends(get_loci_service),
):
    """List all loci sessions."""
    return await service.list(limit, offset)
