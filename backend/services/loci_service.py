"""
Method of Loci service - memory palace walkthrough generation and recall testing.
"""
import difflib
import logging
import uuid
import json
from openai import AsyncOpenAI
from fsrs import Scheduler
import asyncpg

from core import llm
from core.db_queries import insert_capture, insert_extracted_point, insert_question
from core.fsrs_engine import card_to_db_dict, create_new_card
from core.text_chunks import normalise
from models.loci_models import (
    LociCreateRequest,
    LociCreateResponse,
    LociWalkthrough,
    LociRecallRequest,
    LociRecallResponse,
    LociRecallDetail,
    LociListItem,
)

logger = logging.getLogger(__name__)


def same_item(expected: str, recalled: str) -> bool:
    """Same thing, allowing for case, articles, plurals and typos — but not other numbers."""
    def words(text: str) -> list[str]:
        return [w for w in normalise(text).split() if w not in {"a", "an", "the"}]

    a, b = words(expected), words(recalled)
    if [w for w in a if any(c.isdigit() for c in w)] != [w for w in b if any(c.isdigit() for c in w)]:
        return False
    left, right = " ".join(a), " ".join(b)
    return left == right or difflib.SequenceMatcher(None, left, right).ratio() >= 0.8


class LociService:
    def __init__(self, db_pool: asyncpg.Pool, openai_client: AsyncOpenAI, scheduler: Scheduler):
        self.db_pool = db_pool
        self.openai = openai_client
        self.scheduler = scheduler

    async def create(self, request: LociCreateRequest) -> LociCreateResponse:
        """Generate a memory palace for the given items and put its stops up for review."""
        walkthrough = await llm.generate_loci_walkthrough(
            self.openai, request.items, request.palace_theme,
        )
        if len(walkthrough.locations) != len(request.items):
            raise ValueError("The palace came back incomplete. Please try again.")
        # The items are the user's; never let the model reword them.
        for i, (location, item) in enumerate(zip(walkthrough.locations, request.items)):
            location.position, location.item = i + 1, item

        full_narration = "\n\n".join([
            walkthrough.introduction,
            *(loc.narration for loc in walkthrough.locations),
            walkthrough.conclusion,
        ])

        async with self.db_pool.acquire() as conn:
            session_id = str(await conn.fetchval(
                """
                INSERT INTO loci_sessions (title, items, palace_theme, walkthrough_json, full_narration)
                VALUES ($1, $2, $3, $4, $5) RETURNING id
                """,
                request.title,
                json.dumps(request.items),
                walkthrough.palace_theme,
                json.dumps(walkthrough.model_dump()),
                full_narration,
            ))
        capture_id = await self.add_to_reviews(session_id)

        return LociCreateResponse(
            session_id=session_id,
            title=request.title,
            palace_theme=walkthrough.palace_theme,
            total_locations=len(walkthrough.locations),
            walkthrough=walkthrough,
            full_narration=full_narration,
            capture_id=capture_id,
        )

    async def add_to_reviews(self, session_id: str) -> str | None:
        """
        Create one review question per stop ("In your palace X, what is at the front
        door?"). No AI is needed: the palace already says what is where. Returns the
        capture id; calling it again does nothing. None if the palace does not exist.
        """
        async with self.db_pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM loci_sessions WHERE id = $1 FOR UPDATE", uuid.UUID(session_id),
            )
            if not row:
                return None
            if row["capture_id"]:
                return str(row["capture_id"])

            items = json.loads(row["items"])
            stops = json.loads(row["walkthrough_json"])["locations"]
            title = row["title"]
            capture_id = await insert_capture(
                conn, f"{title}\n\n" + "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1)),
                "loci", None,
            )
            for stop, item in zip(stops, items):
                place = stop["location_name"]
                point_id = await insert_extracted_point(
                    conn, capture_id, f"In the memory palace “{title}”, {place} holds: {item}", "list",
                )
                await insert_question(
                    conn, point_id, f"In your memory palace “{title}”, what is at {place}?", item,
                    "recall", "visualization", None, card_to_db_dict(create_new_card()),
                    category="memory_palace",
                )
            await conn.execute(
                "UPDATE captures SET processing_status = 'complete', next_retry_at = NULL WHERE id = $1",
                uuid.UUID(capture_id),
            )
            await conn.execute(
                "UPDATE loci_sessions SET capture_id = $2 WHERE id = $1", row["id"], uuid.UUID(capture_id),
            )
        return capture_id

    async def delete(self, session_id: str) -> bool:
        """Delete a palace together with its review questions."""
        async with self.db_pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "DELETE FROM loci_sessions WHERE id = $1 RETURNING capture_id", uuid.UUID(session_id),
            )
            if row and row["capture_id"]:
                await conn.execute(
                    "DELETE FROM captures WHERE id = $1 AND source_type = 'loci'", row["capture_id"],
                )
        return row is not None

    async def get(self, session_id: str) -> LociCreateResponse | None:
        """Get a loci session by ID."""
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, title, items, palace_theme, walkthrough_json, 
                       full_narration, capture_id, created_at
                FROM loci_sessions WHERE id = $1
                """,
                uuid.UUID(session_id),
            )
        
        if not row:
            return None
        
        walkthrough_data = json.loads(row["walkthrough_json"])
        walkthrough = LociWalkthrough(**walkthrough_data)
        
        return LociCreateResponse(
            session_id=str(row["id"]),
            title=row["title"],
            palace_theme=row["palace_theme"],
            total_locations=len(walkthrough.locations),
            walkthrough=walkthrough,
            full_narration=row["full_narration"],
            capture_id=str(row["capture_id"]) if row["capture_id"] else None,
        )

    async def recall(self, session_id: str, request: LociRecallRequest) -> LociRecallResponse:
        """Evaluate a recall attempt."""
        # Get the session
        session = await self.get(session_id)
        if not session:
            raise ValueError("Session not found")
        
        # Get original items
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT items FROM loci_sessions WHERE id = $1",
                uuid.UUID(session_id),
            )
        
        original_items = json.loads(row["items"])
        recalled_items = request.recalled_items
        
        # Compare items by position, forgiving small spelling differences
        details = []
        correct_count = 0
        
        for i, expected in enumerate(original_items):
            recalled = (recalled_items[i].strip() or None) if i < len(recalled_items) else None
            correct = recalled is not None and same_item(expected, recalled)
            correct_count += correct
            locations = session.walkthrough.locations
            details.append(
                LociRecallDetail(
                    position=i + 1,
                    expected=expected,
                    recalled=recalled,
                    correct=correct,
                    location_hint=f"At {locations[i].location_name}" if i < len(locations) else "",
                )
            )

        try:
            feedback = await llm.evaluate_loci_recall(
                self.openai,
                original_items,
                [item.strip() or "(blank)" for item in recalled_items],
                correct_count,
                len(original_items),
            )
        except Exception as e:
            logger.warning("Recall feedback unavailable: %s", e)
            feedback = f"You recalled {correct_count} of {len(original_items)}. Walk the missed stops once more."

        # Update last_recall_score
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE loci_sessions
                SET last_recall_score = $1, updated_at = NOW()
                WHERE id = $2
                """,
                correct_count,
                uuid.UUID(session_id),
            )
        
        return LociRecallResponse(
            score=correct_count,
            total=len(original_items),
            feedback=feedback,
            correct_order=original_items,
            details=details,
        )

    async def list(self, limit: int = 20, offset: int = 0) -> list[LociListItem]:
        """List all loci sessions."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, title, palace_theme, items, last_recall_score, created_at
                FROM loci_sessions
                ORDER BY created_at DESC
                LIMIT $1 OFFSET $2
                """,
                limit,
                offset,
            )
        
        return [
            LociListItem(
                session_id=str(row["id"]),
                title=row["title"],
                palace_theme=row["palace_theme"],
                total_locations=len(json.loads(row["items"])),
                last_recall_score=row["last_recall_score"],
                created_at=row["created_at"].isoformat(),
            )
            for row in rows
        ]
