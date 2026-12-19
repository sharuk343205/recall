"""
Captures router — create, list, and detail endpoints.
POST /  → create capture (trigger full pipeline)
GET /   → list recent captures
GET /{capture_id} → capture with facts and questions
"""
import uuid as uuid_module
from fastapi import APIRouter, Request, HTTPException, Query, Depends
from core.rate_limiter import rate_limit
from models.capture_models import (
    CaptureRequest, CaptureResponse, CaptureListItem, CaptureDetail, FactItem, QuestionItem,
    URLCaptureRequest, TagItem, TagUpdateRequest,
)
from services.capture_service import CaptureService

router = APIRouter()


def _parse_capture_id(capture_id: str) -> uuid_module.UUID:
    """Validate a path capture_id, raising 422 on a malformed UUID."""
    try:
        return uuid_module.UUID(capture_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid capture ID format")


@router.post("/", response_model=CaptureResponse, dependencies=[Depends(rate_limit(10))])
async def create_capture(body: CaptureRequest, request: Request):
    """Create a new capture — triggers full extraction + question generation pipeline."""
    service = CaptureService(
        db_pool=request.app.state.db_pool,
        openai_client=request.app.state.openai,
        scheduler=request.app.state.scheduler,
    )
    return await service.process(body)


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
            created_at=r["created_at"].isoformat(),
        )
        for r in rows
    ]


@router.post("/url", response_model=CaptureResponse, dependencies=[Depends(rate_limit(5))])
async def create_capture_from_url(body: URLCaptureRequest, request: Request):
    """Fetch a URL, extract its readable text, and run it through the capture pipeline."""
    from core.url_fetcher import fetch_url, extract_text_from_html

    try:
        html = await fetch_url(body.url)
        title, text = extract_text_from_html(html)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    raw_text = f"{title}\n\n{text}" if title else text
    service = CaptureService(
        db_pool=request.app.state.db_pool,
        openai_client=request.app.state.openai,
        scheduler=request.app.state.scheduler,
    )
    return await service.process(CaptureRequest(
        raw_text=raw_text[:50000],
        source_type="url",
        why_it_matters=body.why_it_matters,
    ))


# Declared before /{capture_id} so "tags" is not matched as a capture id.
@router.get("/tags", response_model=list[TagItem])
async def list_tags(request: Request):
    """List every tag with the number of captures using it."""
    async with request.app.state.db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT t.id::text AS id, t.name, COUNT(ct.capture_id) AS count
            FROM tags t
            LEFT JOIN capture_tags ct ON ct.tag_id = t.id
            GROUP BY t.id, t.name
            ORDER BY count DESC, t.name
            """
        )
    return [TagItem(id=r["id"], name=r["name"], count=r["count"]) for r in rows]


@router.put("/{capture_id}/tags", response_model=dict)
async def update_capture_tags(capture_id: str, body: TagUpdateRequest, request: Request):
    """Replace a capture's tags, creating any tag names that don't exist yet."""
    cid = _parse_capture_id(capture_id)
    names = [t.strip() for t in body.tags if t and t.strip()]

    async with request.app.state.db_pool.acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM captures WHERE id = $1", cid)
        if not exists:
            raise HTTPException(status_code=404, detail="Capture not found")

        async with conn.transaction():
            await conn.execute("DELETE FROM capture_tags WHERE capture_id = $1", cid)
            for name in names:
                tag_id = await conn.fetchval(
                    """
                    INSERT INTO tags (name) VALUES ($1)
                    ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
                    RETURNING id
                    """,
                    name,
                )
                await conn.execute(
                    "INSERT INTO capture_tags (capture_id, tag_id) VALUES ($1, $2) "
                    "ON CONFLICT DO NOTHING",
                    cid, tag_id,
                )
    return {"tags": names}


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
    try:
        uuid_module.UUID(capture_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid capture ID format")
    from core.db_queries import get_capture_detail
    result = await get_capture_detail(request.app.state.db_pool, capture_id)
    if not result:
        raise HTTPException(status_code=404, detail="Capture not found")

    c = result["capture"]
    return CaptureDetail(
        id=str(c["id"]),
        raw_text=c["raw_text"],
        source_type=c["source_type"],
        why_it_matters=c.get("why_it_matters"),
        created_at=c["created_at"].isoformat(),
        facts=[
            FactItem(
                id=str(f["id"]),
                content=f["content"],
                content_type=f["content_type"],
                created_at=f["created_at"].isoformat(),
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
