"""Export everything the user has stored, as JSON (complete) or CSV (one row per question)."""
import csv
import io
import json

import asyncpg

_CSV_COLUMNS = [
    "captured_at", "source_type", "source_url", "tags", "fact", "fact_replaced", "question",
    "answer", "question_type", "category", "due", "reviews", "original_text",
]


async def export_json(pool: asyncpg.Pool) -> str:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.id, c.raw_text, c.source_type, c.source_url, c.why_it_matters, c.created_at,
                ARRAY(SELECT t.name FROM capture_tags ct JOIN tags t ON t.id = ct.tag_id
                      WHERE ct.capture_id = c.id ORDER BY t.name) AS tags,
                (SELECT COALESCE(json_agg(json_build_object(
                    'content', p.content, 'type', p.content_type,
                    'replaced', p.superseded_at IS NOT NULL,
                    'replaced_by', (SELECT n.content FROM extracted_points n WHERE n.id = p.superseded_by),
                    'questions', (SELECT COALESCE(json_agg(json_build_object(
                        'question', q.question_text, 'answer', q.answer_text, 'type', q.question_type,
                        'hint', q.mnemonic_hint, 'category', q.category, 'due', q.due,
                        'state', q.state, 'stability', q.stability, 'difficulty', q.difficulty,
                        'last_review', q.last_review,
                        'reviews', (SELECT COALESCE(json_agg(json_build_object(
                            'rating', l.rating, 'answer', l.user_answer, 'feedback', l.ai_feedback,
                            'reviewed_at', l.reviewed_at) ORDER BY l.reviewed_at), '[]')
                            FROM review_logs l WHERE l.question_id = q.id)
                    ) ORDER BY q.created_at), '[]') FROM questions q WHERE q.extracted_point_id = p.id)
                ) ORDER BY p.created_at), '[]')
                FROM extracted_points p WHERE p.capture_id = c.id) AS facts
            FROM captures c ORDER BY c.created_at
            """
        )
        reflections = await conn.fetch(
            "SELECT content, reflected_on, capture_id FROM reflections ORDER BY reflected_on"
        )
        palaces = await conn.fetch(
            "SELECT title, palace_theme, items, walkthrough_json, created_at FROM loci_sessions ORDER BY created_at"
        )
        mixups = await conn.fetch(
            "SELECT said, correction, times_seen, first_seen_at, last_seen_at, resolved_at FROM mixups ORDER BY first_seen_at"
        )
        calls = await conn.fetch(
            "SELECT started_at, summary, next_step, transcript FROM voice_sessions "
            "WHERE transcript IS NOT NULL ORDER BY started_at"
        )
    return json.dumps({
        "captures": [{**dict(r), "facts": json.loads(r["facts"])} for r in rows],
        "mixups": [dict(m) for m in mixups],
        "voice_calls": [{**dict(c), "transcript": json.loads(c["transcript"])["lines"]} for c in calls],
        "reflections": [dict(r) for r in reflections],
        "memory_palaces": [
            {"title": p["title"], "theme": p["palace_theme"], "created_at": p["created_at"],
             "items": json.loads(p["items"]), "walkthrough": json.loads(p["walkthrough_json"])}
            for p in palaces
        ],
    }, indent=2, ensure_ascii=False, default=str)


def _cell(value) -> str:
    """Stop spreadsheet apps from running captured text as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


async def export_csv(pool: asyncpg.Pool) -> str:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.created_at AS captured_at, c.source_type, c.source_url,
                   (SELECT string_agg(t.name, ', ' ORDER BY t.name) FROM capture_tags ct
                    JOIN tags t ON t.id = ct.tag_id WHERE ct.capture_id = c.id) AS tags,
                   p.content AS fact, p.superseded_at IS NOT NULL AS fact_replaced,
                   q.question_text AS question, q.answer_text AS answer, q.question_type, q.category,
                   q.due, (SELECT COUNT(*) FROM review_logs l WHERE l.question_id = q.id) AS reviews,
                   c.raw_text AS original_text
            FROM captures c
            LEFT JOIN extracted_points p ON p.capture_id = c.id
            LEFT JOIN questions q ON q.extracted_point_id = p.id
            ORDER BY c.created_at, p.created_at, q.created_at
            """
        )
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(_CSV_COLUMNS)
    writer.writerows([_cell(r[c]) for c in _CSV_COLUMNS] for r in rows)
    return out.getvalue()
