"""
Captures router.
POST /                    → capture text (runs the full pipeline)
POST /url                 → capture a web page, PDF link or YouTube video
POST /file                → capture an uploaded PDF or text file
GET  /                    → list recent captures
GET  /export/{format}     → download everything (json or csv)
GET  /tags                → list tags
GET  /{capture_id}        → capture with facts and questions
POST /{capture_id}/retry  → process a capture again after a failure
PUT  /{capture_id}/tags   → replace its tags
DELETE /{capture_id}      → delete it
"""
import asyncio
from datetime import date
from typing import Annotated, Literal
import uuid as uuid_module
from fastapi import APIRouter, Request, HTTPException, Query, Depends, File, Form, UploadFile
from fastapi.responses import Response
from core.rate_limiter import rate_limit
from models.capture_models import (
    CaptureRequest, CaptureResponse, CaptureListItem, CaptureDetail, FactItem, QuestionItem,
    URLCaptureRequest, TagItem, TagUpdateRequest,
)
from core.db_queries import list_all_tags, set_capture_tags
from core.url_fetcher import (
    MAX_PDF_BYTES, MAX_TEXT_LENGTH, extract_text_from_pdf, fetch_document,
)
from services.capture_service import CaptureBusy, CaptureService
from services.export_service import export_csv, export_json

router = APIRouter()


def _service(request: Request) -> CaptureService:
    return CaptureService(
        db_pool=request.app.state.db_pool,
        openai_client=request.app.state.openai,
        scheduler=request.app.state.scheduler,
    )


def _parse_capture_id(capture_id: str) -> uuid_module.UUID:
    """Validate a path capture_id, raising 422 on a malformed UUID."""
    try:
        return uuid_module.UUID(capture_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid capture ID format")


@router.post("/", response_model=CaptureResponse, dependencies=[Depends(rate_limit(10))])
async def create_capture(body: CaptureRequest, request: Request):
    """Create a new capture — triggers full extraction + question generation pipeline."""
    return await _service(request).process(body)


@router.get("/", response_model=list[CaptureListItem])
async def list_captures(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """List recent captures with fact count."""
    from core.db_queries import list_captures as db_list_captures
    rows = await db_list_captures(request.app.state.db_pool, limit, offset)
    return [
        CaptureListItem(
            id=str(r["id"]),
            raw_text=r["raw_text"][:200],  # Truncate for list view
            source_type=r["source_type"],
            facts_count=r["facts_count"],
            status=r["processing_status"],
            tags=r["tags"],
            created_at=r["created_at"].isoformat(),
        )
        for r in rows
    ]


@router.post("/url", response_model=CaptureResponse, dependencies=[Depends(rate_limit(5))])
async def create_capture_from_url(body: URLCaptureRequest, request: Request):
    """Fetch a web page, PDF or YouTube transcript and run it through the capture pipeline."""
    try:
        document = await fetch_document(body.url.strip())
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return await _service(request).process(CaptureRequest(
        raw_text=document.full_text,
        source_type=document.source_type,
        source_url=body.url.strip(),
        why_it_matters=body.why_it_matters,
        tags=body.tags,
    ))


@router.post("/file", response_model=CaptureResponse, dependencies=[Depends(rate_limit(5))])
async def create_capture_from_file(
    request: Request,
    file: Annotated[UploadFile, File()],
    why_it_matters: Annotated[str | None, Form(max_length=1000)] = None,
):
    """Capture an uploaded PDF or plain-text file."""
    data = await file.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="Files can be at most 20 MB.")
    name = (file.filename or "").strip()
    try:
        if data.startswith(b"%PDF"):
            title, text = await asyncio.to_thread(extract_text_from_pdf, data)
            source_type = "pdf"
        else:
            title, text, source_type = "", data.decode("utf-8").replace("\x00", "").strip(), "text"
            if not text:
                raise ValueError("This file is empty.")
    except UnicodeDecodeError:
        raise HTTPException(status_code=422, detail="Only PDF and text files are supported.")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return await _service(request).process(CaptureRequest(
        raw_text=f"{title or name}\n\n{text}"[:MAX_TEXT_LENGTH],
        source_type=source_type,
        why_it_matters=why_it_matters,
    ))


# Declared before /{capture_id} so "export" and "tags" are not matched as a capture id.
@router.get("/export/{format}")
async def export_everything(format: Literal["json", "csv"], request: Request):
    """Download every capture, fact, question and review."""
    export = export_json if format == "json" else export_csv
    return Response(
        await export(request.app.state.db_pool),
        media_type="application/json" if format == "json" else "text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="recall-{date.today()}.{format}"'},
    )


@router.get("/tags", response_model=list[TagItem])
async def list_tags(request: Request):
    """List every tag with the number of captures using it."""
    return [TagItem(**t) for t in await list_all_tags(request.app.state.db_pool)]


@router.post("/{capture_id}/retry", response_model=CaptureResponse, dependencies=[Depends(rate_limit(10))])
async def retry_capture(capture_id: str, request: Request):
    """Process a capture again after a failure. Nothing is stored twice."""
    cid = _parse_capture_id(capture_id)
    try:
        result = await _service(request).retry(str(cid))
    except CaptureBusy:
        raise HTTPException(status_code=409, detail="This capture is being processed right now.")
    if result is None:
        raise HTTPException(status_code=404, detail="Nothing to retry for this capture.")
    return result


@router.put("/{capture_id}/tags", response_model=dict)
async def update_capture_tags(capture_id: str, body: TagUpdateRequest, request: Request):
    """Replace a capture's tags, creating any tag names that don't exist yet."""
    cid = _parse_capture_id(capture_id)
    names = list(dict.fromkeys(t.strip()[:100] for t in body.tags if t.strip()))

    async with request.app.state.db_pool.acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM captures WHERE id = $1", cid)
        if not exists:
            raise HTTPException(status_code=404, detail="Capture not found")

        async with conn.transaction():
            return {"tags": await set_capture_tags(conn, str(cid), names)}


@router.delete("/{capture_id}", response_model=dict)
async def delete_capture(capture_id: str, request: Request):
    """Delete a capture. Extracted points, questions, and tag links cascade."""
    cid = _parse_capture_id(capture_id)
    async with request.app.state.db_pool.acquire() as conn:
        result = await conn.execute("DELETE FROM captures WHERE id = $1", cid)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Capture not found")
    return {"ok": True}


@router.get("/{capture_id}", response_model=CaptureDetail)
async def get_capture(capture_id: str, request: Request):
    """Get a capture with its extracted facts and generated questions."""
    _parse_capture_id(capture_id)
    from core.db_queries import get_capture_detail
    result = await get_capture_detail(request.app.state.db_pool, capture_id)
    if not result:
        raise HTTPException(status_code=404, detail="Capture not found")

    c = result["capture"]
    return CaptureDetail(
        id=str(c["id"]),
        raw_text=c["raw_text"],
        source_type=c["source_type"],
        source_url=c["source_url"],
        status=c["processing_status"],
        next_retry_at=c["next_retry_at"].isoformat() if c["next_retry_at"] else None,
        tags=result["tags"],
        why_it_matters=c.get("why_it_matters"),
        created_at=c["created_at"].isoformat(),
        facts=[
            FactItem(
                id=str(f["id"]),
                content=f["content"],
                content_type=f["content_type"],
                created_at=f["created_at"].isoformat(),
                also_seen=f["also_seen"],
                from_other_capture=f["from_other_capture"],
                replaced_by=f["replaced_by"],
            )
            for f in result["facts"]
        ],
        questions=[
            QuestionItem(
                id=str(q["id"]),
                question_text=q["question_text"],
                answer_text=q["answer_text"],
                question_type=q["question_type"],
                technique_used=q.get("technique_used"),
                mnemonic_hint=q.get("mnemonic_hint"),
                state=q["state"],
                due=q["due"].isoformat(),
            )
            for q in result["questions"]
        ],
    )
