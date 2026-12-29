"""
End-to-end tests of the API against a real, throwaway Postgres database.

Only the AI is faked (see FakeAI). Set TEST_DATABASE_URL to the maintenance database
of a server with pgvector; by default the server from DATABASE_URL is used. A new
database is created for the run and dropped afterwards; no existing one is touched.
"""
import asyncio
import base64
import hashlib
import io
import json
import math
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
import pytest_asyncio
import requests
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import main
from config import settings
from core import llm, push
from core.fsrs_engine import load_scheduler
from core.question_checks import find_problems, hint_is_safe, is_usable
from core.rate_limiter import _limiter
from core.text_chunks import split_text
from core.url_fetcher import _is_ip_blocked, extract_text_from_html, youtube_id
from db import create_db_pool
from migrate import run_migrations
from models.capture_models import (
    ExtractedFacts, Fact, FactDecision, FactDecisions, GeneratedQuestion, GeneratedQuestions,
    QuestionReview, QuestionReviews, TidyVerdict,
)
from models.loci_models import LociLocation, LociWalkthrough
from models.review_models import AnswerEvaluation
from services import background, notification_service
from services.capture_service import CaptureService
from services.learning_service import MIN_REVIEWS_TO_TUNE, LearningService, weighted_kappa
from services.loci_service import same_item
from services.memory_service import MemoryService
from services.notification_service import NotificationService


class FakeAI:
    """
    Facts are the lines of the text starting with "- ". Each gets one question. Two
    facts are 'about the same thing' when their first two words match.
    """

    def __init__(self):
        self.down: set[str] = set()
        self.calls: list[str] = []
        self.decide = None       # override compare_facts
        self.reviews = None      # override review_questions
        self.questions = None    # override generate_questions
        self.evaluation = AnswerEvaluation(score="correct", feedback="Yes.", suggested_rating=3)

    def _enter(self, name):
        self.calls.append(name)
        if name in self.down:
            raise RuntimeError(f"{name} is down")

    async def extract_facts(self, client, text, why=None):
        self._enter("extract")
        lines = [l[2:].strip() for l in text.splitlines() if l.startswith("- ")]
        return ExtractedFacts(topic="t", facts=[Fact(content=l, content_type="fact") for l in lines[:7]])

    async def compare_facts(self, client, new, known):
        self._enter("compare")
        if self.decide:
            return FactDecisions(decisions=self.decide(new, known))
        return FactDecisions(decisions=[FactDecision(new_index=i, action="new") for i in range(len(new))])

    async def judge_fact_pair(self, client, a, source_a, b, source_b):
        self._enter("judge")
        return TidyVerdict(relation="conflict", reason="They disagree.")

    async def generate_questions(self, client, facts, max_questions=5, categories=None):
        self._enter("questions")
        if self.questions:
            return GeneratedQuestions(questions=self.questions)
        return GeneratedQuestions(questions=[
            GeneratedQuestion(
                question_text=f"What do you know about item {hashlib.md5(f['content'].encode()).hexdigest()[:6]}?",
                answer_text=f["content"], question_type="recall", fact_index=i,
                technique="analogy", hint="think of a library", category="Data Bases",
            ) for i, f in enumerate(facts)
        ])

    async def review_questions(self, client, items):
        self._enter("review")
        return QuestionReviews(reviews=self.reviews or [
            QuestionReview(index=i["index"], verdict="keep") for i in items
        ])

    async def evaluate_answer(self, client, question, expected, answer, earlier_mixup=None):
        self._enter("evaluate")
        self.earlier_mixup = earlier_mixup
        return self.evaluation.model_copy()

    async def generate_loci_walkthrough(self, client, items, theme=None):
        self._enter("palace")
        return LociWalkthrough(palace_theme="house", introduction="In.", conclusion="Out.", locations=[
            LociLocation(position=9, location_name=f"stop {i}", item="reworded", vivid_image="v", narration="n")
            for i in range(len(items))
        ])

    async def evaluate_loci_recall(self, *args):
        self._enter("palace_feedback")
        return "Nice."

    async def synthesize_answer(self, client, query, context):
        self._enter("synthesize")
        return {"answer": context, "has_answer": True}

    async def embed(self, client, texts):
        """Same first two words → similar vectors; same text → same vector."""
        self._enter("embed")

        def vector(text):
            words = text.lower().split()
            topic = random.Random(" ".join(words[:2])).choices(range(-9, 10), k=1536)
            detail = random.Random(text).choices(range(-9, 10), k=1536)
            v = [t + 0.6 * d for t, d in zip(topic, detail)]
            size = math.sqrt(sum(x * x for x in v))
            return [x / size for x in v]
        return [vector(t) for t in texts]


def _server_and(name: str) -> str:
    parts = urlsplit(os.environ.get("TEST_DATABASE_URL") or settings.DATABASE_URL)
    return urlunsplit(parts._replace(path=f"/{name}"))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def database():
    name = f"recall_test_{uuid.uuid4().hex[:10]}"
    try:
        admin = await asyncpg.connect(_server_and("postgres"))
    except OSError as e:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"No Postgres server: {e}")
    await admin.execute(f'CREATE DATABASE "{name}"')
    try:
        await run_migrations(_server_and(name))
        yield _server_and(name)
    finally:
        await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        await admin.close()


@pytest_asyncio.fixture(loop_scope="module")
async def app(database, monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_URL", database)
    monkeypatch.setattr(settings, "API_KEY", "")
    monkeypatch.setattr(settings, "COHERE_API_KEY", "")
    ai = FakeAI()
    for name in ("extract_facts", "compare_facts", "judge_fact_pair", "generate_questions",
                 "review_questions", "evaluate_answer", "generate_loci_walkthrough",
                 "evaluate_loci_recall", "synthesize_answer"):
        monkeypatch.setattr(llm, name, getattr(ai, name))
    monkeypatch.setattr("core.embedder.embed_texts", ai.embed)
    monkeypatch.setattr("services.capture_service.embed_texts", ai.embed)

    pool = await create_db_pool()
    async with pool.acquire() as conn:
        tables = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
            "AND tablename NOT IN ('schema_migrations', 'learning_settings')"
        )
        await conn.execute(f"TRUNCATE {', '.join(t['tablename'] for t in tables)} CASCADE")
        await conn.execute("UPDATE learning_settings SET desired_retention = 0.9, fsrs_parameters = NULL, last_tidy_at = NULL")
    _limiter._requests.clear()
    state = main.app.state
    state.db_pool, state.openai, state.scheduler = pool, None, await load_scheduler(pool)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://test")

    async def one(sql, *args):
        async with pool.acquire() as conn:
            return await conn.fetchval(sql, *args)

    async def run(sql, *args):
        async with pool.acquire() as conn:
            return await conn.execute(sql, *args)

    yield SimpleNamespace(ai=ai, pool=pool, http=client, one=one, run=run, state=state, app=main.app)
    await client.aclose()
    await pool.close()


pytestmark = pytest.mark.asyncio(loop_scope="module")


async def capture(app, text, **fields):
    r = await app.http.post("/api/captures/", json={"raw_text": text, **fields})
    assert r.status_code == 200, r.text
    return r.json()


async def due_ids(app):
    return [q["question_id"] for q in (await app.http.get("/api/reviews/due?limit=50")).json()["questions"]]


# -- migrations -----------------------------------------------------------

async def test_migrations_run_once(database):
    assert await run_migrations(database) == []


# -- capture: nothing is lost ----------------------------------------------

async def test_capture_stores_everything(app):
    r = await capture(app, "- Paris is the capital\n- Water boils at 100", tags=["geo", " geo "], source_url="https://e.org")
    assert (r["status"], r["facts_count"], r["questions_count"]) == ("complete", 2, 2)
    detail = (await app.http.get(f"/api/captures/{r['capture_id']}")).json()
    assert detail["tags"] == ["geo"] and detail["source_url"] == "https://e.org"
    assert detail["status"] == "complete" and detail["next_retry_at"] is None
    listed = (await app.http.get("/api/captures/")).json()[0]
    assert listed["tags"] == ["geo"] and listed["facts_count"] == 2
    assert await app.one("SELECT DISTINCT category FROM questions") == "data_bases"
    assert await app.one("SELECT COUNT(*) FROM capture_chunks WHERE embedding IS NOT NULL") == 1


async def test_failed_extraction_keeps_text_and_retries_itself(app):
    app.ai.down = {"extract"}
    r = await capture(app, "- Paris is the capital")
    assert r["status"] == "extraction_failed" and r["capture_id"]
    assert await app.one("SELECT raw_text FROM captures") == "- Paris is the capital"
    assert await background.retry_captures(app.app) == 0  # not time yet

    app.ai.down = set()
    await app.run("UPDATE captures SET next_retry_at = NOW()")
    assert await background.retry_captures(app.app) == 1
    assert await app.one("SELECT processing_status FROM captures") == "complete"
    assert await app.one("SELECT COUNT(*) FROM questions") == 1
    assert await background.retry_captures(app.app) == 0


async def test_retries_stop_eventually(app):
    app.ai.down = {"extract"}
    cid = (await capture(app, "- a b"))["capture_id"]
    for _ in range(10):
        await app.run("UPDATE captures SET next_retry_at = NOW() WHERE next_retry_at IS NOT NULL")
        await background.retry_captures(app.app)
    assert app.ai.calls.count("extract") == 6
    app.ai.down = set()  # a manual retry still works
    r = await app.http.post(f"/api/captures/{cid}/retry")
    assert r.json()["status"] == "complete"


async def test_failed_questions_are_retried_without_repeating_facts(app):
    app.ai.down = {"questions"}
    r = await capture(app, "- Paris is the capital\n- Water boils at 100")
    assert (r["status"], r["facts_count"]) == ("questions_failed", 2)
    app.ai.down = set()
    r = (await app.http.post(f"/api/captures/{r['capture_id']}/retry")).json()
    assert (r["status"], r["questions_count"]) == ("complete", 2)
    assert await app.one("SELECT COUNT(*) FROM extracted_points") == 2


async def test_crash_mid_capture_is_picked_up(app):
    from core.db_queries import insert_capture
    cid = await insert_capture(app.pool, "- Paris is the capital", "text", None)
    assert (await app.http.post(f"/api/captures/{cid}/retry")).status_code == 409  # still leased
    await app.run("UPDATE captures SET next_retry_at = NOW()")
    await background.retry_captures(app.app)
    assert await app.one("SELECT processing_status FROM captures") == "complete"


async def test_embedding_outage_heals(app):
    app.ai.down = {"embed"}
    r = await capture(app, "- Paris is the capital")
    assert r["status"] == "complete"
    assert await app.one("SELECT COUNT(*) FROM extracted_points WHERE embedding IS NULL") == 1
    app.ai.down = set()
    await background.index_captures(app.app)
    assert await app.one("SELECT COUNT(*) FROM extracted_points WHERE embedding IS NULL") == 0


async def test_no_facts_is_saved_and_not_retried(app):
    r = await capture(app, "just rambling")
    assert r["status"] == "no_facts" and r["capture_id"]
    assert await app.one("SELECT next_retry_at FROM captures") is None


async def test_long_text_is_read_in_sections(app):
    filler = "word " * 2000
    r = await capture(app, "\n".join(f"- fact{i} number {i}\n{filler}" for i in range(4)))
    assert r["facts_count"] == 4 and app.ai.calls.count("extract") >= 3
    r = await capture(app, "- the start of it\n" + "word " * 20000)
    assert "This was long" in r["message"]


async def test_capture_with_children_can_be_deleted(app):
    r = await app.http.post("/api/reflections/", json={"content": "- Paris is the capital"})
    cid = r.json()["capture_id"]
    assert (await app.http.delete(f"/api/captures/{cid}")).status_code == 200
    assert await app.one("SELECT COUNT(*) FROM reflections") == 1


# -- memory: repeats, corrections, conflicts --------------------------------

async def test_same_capture_twice_adds_nothing(app):
    await capture(app, "- The GIL allows one thread\n- Python has threads")
    before = await app.one("SELECT COUNT(*) FROM questions")
    r = await capture(app, "- the GIL allows one thread.\n- Python has threads")
    assert (r["status"], r["facts_count"], r["duplicates_count"]) == ("complete", 0, 2)
    assert await app.one("SELECT COUNT(*) FROM extracted_points") == 2
    assert await app.one("SELECT COUNT(*) FROM questions") == before
    detail = (await app.http.get(f"/api/captures/{r['capture_id']}")).json()
    assert [f["from_other_capture"] for f in detail["facts"]] == [True, True]
    assert detail["facts"][0]["also_seen"] == 1 and len(detail["questions"]) == 2


async def test_correction_replaces_old_fact_and_can_be_undone(app):
    await capture(app, "- Project deadline is May 1")
    old_question = (await due_ids(app))[0]
    app.ai.decide = lambda new, known: [FactDecision(new_index=0, action="replaces", known_index=0, reason="new date")]
    r = await capture(app, "- Project deadline is June 9")
    assert r["replaced_count"] == 1
    due = await due_ids(app)
    assert old_question not in due and len(due) == 1

    history = (await app.http.get("/api/memory/history")).json()
    assert history[0]["content"].endswith("May 1") and history[0]["replaced_by"].endswith("June 9")
    assert (await app.http.post(f"/api/memory/facts/{history[0]['id']}/restore")).status_code == 200
    assert old_question in await due_ids(app)


async def test_article_cannot_overwrite_what_the_user_wrote(app):
    await capture(app, "- Project deadline is May 1")
    app.ai.decide = lambda new, known: [FactDecision(new_index=0, action="replaces", known_index=0, reason="other date")]
    r = await capture(app, "- Project deadline is June 9", source_type="url")
    assert (r["replaced_count"], r["conflicts_count"]) == (0, 1)
    [s] = (await app.http.get("/api/memory/suggestions")).json()
    assert s["kind"] == "conflict"
    url = f"/api/memory/suggestions/{s['id']}/resolve"
    assert (await app.http.post(url, json={"keep_id": str(uuid.uuid4())})).status_code == 422
    assert (await app.http.post(url, json={"keep_id": s["keep_id"]})).status_code == 200
    assert (await app.http.post(url, json={"keep_id": s["keep_id"]})).status_code == 404
    assert await app.one("SELECT COUNT(*) FROM extracted_points WHERE superseded_at IS NULL") == 1


async def test_bad_model_indexes_are_ignored(app):
    await capture(app, "- Project deadline is May 1")
    app.ai.decide = lambda new, known: [
        FactDecision(new_index=7, action="duplicate", known_index=0),
        FactDecision(new_index=0, action="duplicate", known_index=99),
    ]
    assert (await capture(app, "- Project deadline is June 9"))["facts_count"] == 1


async def test_tidy_suggests_and_merges_existing_repeats(app):
    await capture(app, "- The GIL allows one thread")
    async with app.pool.acquire() as conn:  # an old duplicate from before the memory layer
        cid = await conn.fetchval("INSERT INTO captures (raw_text, source_type) VALUES ('x', 'text') RETURNING id")
        await conn.execute(
            "INSERT INTO extracted_points (capture_id, content, content_type, embedding) "
            "SELECT $1, 'The GIL allows one thread!', content_type, embedding FROM extracted_points", cid)
    assert (await app.http.post("/api/memory/tidy")).json() == {"suggestions": 1}
    assert "judge" not in app.ai.calls  # identical wording needs no AI
    assert (await app.http.post("/api/memory/tidy")).json() == {"suggestions": 0}
    [s] = (await app.http.get("/api/memory/suggestions")).json()
    assert s["kind"] == "duplicate" and s["keep_content"].endswith("thread")  # the one with questions
    await app.http.post(f"/api/memory/suggestions/{s['id']}/resolve", json={"keep_id": s["keep_id"]})
    assert await app.one("SELECT superseded_reason FROM extracted_points WHERE id = $1", uuid.UUID(s["other_id"])) == "merged"
    assert await app.one("SELECT COUNT(*) FROM point_sources") == 1


async def test_nightly_tidy_runs_once_a_night(app):
    async with app.pool.acquire() as conn:
        hour = await conn.fetchval("SELECT EXTRACT(hour FROM LOCALTIME)::int")
    await background.nightly_tidy(app.app)
    ran = await app.one("SELECT last_tidy_at IS NOT NULL FROM learning_settings")
    assert ran == (2 <= hour <= 5)


# -- question quality --------------------------------------------------------

async def test_question_gate():
    assert "cloze question has no _____ blank" in find_problems("The capital is", "Paris", "cloze")
    assert not is_usable("Is Paris the capital of France?", "Paris", "recall")
    assert is_usable("The capital of France is _____.", "Paris", "cloze")
    assert "yes/no question" in find_problems("Is water wet?", "Because", "recall")
    assert "the answer is a long list" in find_problems("Name them", "a, b, c, d, e", "recall")
    assert not hint_is_safe("Rhymes with Paris", "Paris") and not hint_is_safe(" ", "x")


async def test_reviewer_can_drop_and_rewrite(app):
    q = lambda text, answer, i=0: GeneratedQuestion(question_text=text, answer_text=answer, question_type="recall", fact_index=i, technique="analogy", hint="h")
    app.ai.questions = [q("What is it?", "Paris"), q("Bad", "bad thing"), q("Which city is Paris?", "Paris"), q("Which city?", "Rome", 44)]
    app.ai.reviews = [
        QuestionReview(index=0, verdict="rewrite", question_text="Which city is the capital of France?", answer_text="Paris", hint_ok=False),
        QuestionReview(index=1, verdict="drop"),
        QuestionReview(index=2, verdict="keep"),  # leaks its answer: the hard gate still stops it
    ]
    r = await capture(app, "- Paris is the capital of France")
    assert r["questions_count"] == 1
    async with app.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM questions")
    assert row["question_text"] == "Which city is the capital of France?"
    assert row["mnemonic_hint"] is None and row["technique_used"] is None


# -- review ------------------------------------------------------------------

async def test_only_due_cards_come_up(app):
    await capture(app, "- Paris is the capital\n- Water boils at 100")
    first, second = await due_ids(app)
    rated = (await app.http.post("/api/reviews/rate", json={"question_id": first, "rating": 3})).json()
    assert rated["interval_days"] > 0 and rated["is_leech"] is False
    assert await due_ids(app) == [second]  # a card in learning waits for its time too
    assert (await app.http.get("/api/stats/dashboard")).json()["due_today"] == 1


async def test_reset_starts_over_and_card_still_works(app):
    await capture(app, "- Paris is the capital")
    [qid] = await due_ids(app)
    for _ in range(2):
        await app.http.post("/api/reviews/rate", json={"question_id": qid, "rating": 4})
    r = await app.http.post(f"/api/questions/{qid}/reschedule", json={"action": "reset"})
    assert r.status_code == 200 and r.json()["state"] == 1
    assert await app.one("SELECT stability FROM questions") is None
    assert (await app.http.post("/api/reviews/rate", json={"question_id": qid, "rating": 3})).status_code == 200


async def test_leech_is_flagged(app):
    await capture(app, "- Paris is the capital")
    [qid] = await due_ids(app)
    results = [(await app.http.post("/api/reviews/rate", json={"question_id": qid, "rating": 1})).json() for _ in range(4)]
    assert [r["is_leech"] for r in results] == [False, False, False, True]


async def test_second_try_is_never_good(app):
    await capture(app, "- Paris is the capital")
    [qid] = await due_ids(app)
    app.ai.evaluation = AnswerEvaluation(score="partial", feedback="Close", suggested_rating=4, nudge="Think of France")
    r = (await app.http.post("/api/reviews/evaluate", json={"question_id": qid, "user_answer": "x"})).json()
    assert r["nudge"] == "Think of France" and r["suggested_rating"] == 2
    app.ai.evaluation = AnswerEvaluation(score="correct", feedback="Yes", suggested_rating=4)
    r = (await app.http.post("/api/reviews/evaluate", json={"question_id": qid, "user_answer": "x", "attempt": 2})).json()
    assert r["suggested_rating"] == 2 and r["nudge"] is None
    r = (await app.http.post("/api/reviews/evaluate", json={"question_id": qid, "user_answer": "x", "hint_used": True})).json()
    assert r["suggested_rating"] == 3


async def test_daily_session_mixes_topics_and_limits_new_cards(app):
    for n in range(4):
        await capture(app, "\n".join(f"- topic{n}{i} thing {i}" for i in range(6)))
    async with app.pool.acquire() as conn:
        ids = [r["id"] for r in await conn.fetch("SELECT id FROM questions ORDER BY id")]
        for i, qid in enumerate(ids[:12]):
            await conn.execute(
                "UPDATE questions SET state = 2, stability = $2, difficulty = 5, last_review = NOW() - INTERVAL '30 days', "
                "due = NOW() - INTERVAL '1 day', category = $3 WHERE id = $1", qid, 1.0 + i * 10, "ab"[i % 2])
    r = (await app.http.get("/api/reviews/daily")).json()
    assert r["total_due"] == 24 and len(r["questions"]) == 10
    chosen = [q["question_id"] for q in r["questions"]]
    assert set(chosen) >= {str(i) for i in ids[:6]}  # the six weakest memories
    assert sum(uuid.UUID(c) not in ids[:12] for c in chosen) == 4
    assert [q["category"] for q in r["questions"]][:6:3] != []
    assert len({q["category"] for q in r["questions"][:3]}) == 3


async def test_focus_session_by_category(app):
    await capture(app, "- Paris is the capital")
    body = {"categories": ["data_bases"]}
    assert (await app.http.post("/api/reviews/focus-session", json=body)).json()["total_due"] == 1
    assert (await app.http.post("/api/reviews/focus-session", json={"categories": ["x"]})).json()["total_due"] == 0


async def test_streak_survives_until_the_day_is_missed(app):
    await capture(app, "- Paris is the capital")
    [qid] = await due_ids(app)
    async with app.pool.acquire() as conn:
        for days in (1, 2, 3, 5):
            await conn.execute("INSERT INTO review_logs (question_id, rating, state, reviewed_at) VALUES ($1, 3, 1, NOW() - make_interval(days => $2))", uuid.UUID(qid), days)
    assert (await app.http.get("/api/stats/dashboard")).json()["streak_days"] == 3
    info = (await app.http.get("/api/stats/streak-info")).json()
    assert info["current_streak"] == 3 and info["streak_at_risk"] is True
    analytics = (await app.http.get("/api/stats/analytics")).json()
    assert analytics["mastery_distribution"]["new"] == 1
    for path in ("activity", "weak-areas", "retention-curve", "topic-coverage", "weak-categories"):
        assert (await app.http.get(f"/api/stats/{path}")).status_code == 200, path
    assert (await app.http.get("/api/questions/stats/summary")).status_code == 200
    assert (await app.http.get(f"/api/questions/{qid}")).status_code == 200


# -- scheduling and grading ----------------------------------------------------

async def test_target_retention_changes_intervals(app):
    async def interval(retention):
        r = await app.http.put("/api/learning/settings", json={"desired_retention": retention})
        assert r.json()["desired_retention"] == retention
        app.state.scheduler.enable_fuzzing = False
        await app.run("UPDATE questions SET state = 2, stability = 20, difficulty = 5, last_review = NOW() - INTERVAL '20 days', due = NOW()")
        return (await app.http.post("/api/reviews/rate", json={"question_id": qid, "rating": 3})).json()["interval_days"]
    await capture(app, "- Paris is the capital")
    [qid] = await due_ids(app)
    assert await interval(0.95) < await interval(0.8)
    assert (await app.http.put("/api/learning/settings", json={"desired_retention": 0.5})).status_code == 422


async def test_tuning_needs_history_then_personalises(app):
    assert (await app.http.post("/api/learning/tune")).status_code == 409
    rng = random.Random(3)
    async with app.pool.acquire() as conn:
        cid = await conn.fetchval("INSERT INTO captures (raw_text, source_type) VALUES ('x','text') RETURNING id")
        pid = await conn.fetchval("INSERT INTO extracted_points (capture_id, content, content_type) VALUES ($1,'x','fact') RETURNING id", cid)
        rows = []
        for _ in range(120):
            qid = await conn.fetchval("INSERT INTO questions (extracted_point_id, question_text, answer_text, question_type) VALUES ($1,'q','a','recall') RETURNING id", pid)
            when, stability = datetime.now(timezone.utc) - timedelta(days=300), 1.5
            for k in range(5):  # a learner who forgets fast
                gap = [0, 1, 3, 8, 20][k]
                when += timedelta(days=gap)
                recalled = k == 0 or rng.random() < 0.9 ** (gap / stability)
                rows.append((qid, 3 if recalled else 1, when))
                stability *= 1.8 if recalled else 0.5
        await conn.executemany("INSERT INTO review_logs (question_id, rating, state, reviewed_at) VALUES ($1,$2,2,$3)", rows)
    assert len(rows) >= MIN_REVIEWS_TO_TUNE
    before = tuple(app.state.scheduler.parameters)
    r = await app.http.post("/api/learning/tune")
    assert r.status_code == 200 and r.json()["personalised"] is True
    assert tuple(app.state.scheduler.parameters) != before
    assert tuple((await load_scheduler(app.pool)).parameters) == tuple(app.state.scheduler.parameters)
    assert (await app.http.delete("/api/learning/tune")).json()["personalised"] is False


async def test_grading_agreement(app):
    assert weighted_kappa([(1, 1), (2, 2), (3, 3), (4, 4)]) == 1
    assert weighted_kappa([(1, 4), (4, 1)]) == -1
    assert weighted_kappa([(3, 3)]) is None and weighted_kappa([]) is None
    await capture(app, "- Paris is the capital")
    [qid] = await due_ids(app)
    for suggested, rating in ((3, 3), (1, 3), (4, 3)):
        await app.http.post("/api/reviews/rate", json={"question_id": qid, "rating": rating, "suggested_rating": suggested, "user_answer": "a"})
    r = (await app.http.get("/api/learning/grading")).json()
    assert (r["answers"], r["too_strict"], r["too_generous"]) == (3, 1, 1)
    assert r["exact_match"] == 0.333 and len(r["disagreements"]) == 2


async def test_ai_calls_are_logged(app):
    class Responses:
        async def create(self, **kwargs):
            return SimpleNamespace(output_text="hi", usage=SimpleNamespace(input_tokens=5, output_tokens=2))
    llm.set_call_log(app.pool)
    try:
        client = SimpleNamespace(responses=Responses())
        assert await llm._call(client, "demo", "prompt", "x", 0, 10) == "hi"
        await asyncio.gather(*llm._log_tasks)
    finally:
        llm.set_call_log(None)
    [row] = (await app.http.get("/api/learning/ai-usage")).json()["by_purpose"]
    assert (row["purpose"], row["calls"], row["input_tokens"], row["failures"]) == ("demo", 1, 5, 0)


# -- search ---------------------------------------------------------------------

async def test_search_finds_raw_text_and_rejects_unrelated(app):
    await capture(app, "- Paris is the capital\nThe hotel wifi code was Zebrafish77")
    r = (await app.http.post("/api/knowledge/search", json={"query": "Zebrafish77"})).json()
    assert r["has_answer"] and r["sources"][0]["content_type"] == "original text"
    r = (await app.http.post("/api/knowledge/search", json={"query": "quantum chromodynamics"})).json()
    assert r["has_answer"] is False and r["sources"] == []


async def test_search_hides_replaced_facts(app):
    await capture(app, "- Project deadline is May 1")
    await app.run("DELETE FROM capture_chunks")
    await app.run("UPDATE extracted_points SET superseded_at = NOW()")
    r = (await app.http.post("/api/knowledge/search", json={"query": "Project deadline"})).json()
    assert r["sources"] == []
    assert (await app.http.get("/api/graph/data?limit=199")).json()["nodes"] == []


# -- palace -----------------------------------------------------------------------

async def test_palace_becomes_reviews(app):
    r = await app.http.post("/api/loci/create", json={"title": "Shop", "items": ["eggs", "milk", "7 apples"]})
    assert r.status_code == 200, r.text
    palace = r.json()
    assert [l["item"] for l in palace["walkthrough"]["locations"]] == ["eggs", "milk", "7 apples"]
    assert palace["capture_id"] and len(await due_ids(app)) == 3
    sid = palace["session_id"]
    again = await app.http.post(f"/api/loci/{sid}/reviews")
    assert again.json()["capture_id"] == palace["capture_id"] and len(await due_ids(app)) == 3

    app.ai.down = {"palace_feedback"}
    r = (await app.http.post(f"/api/loci/{sid}/recall", json={"recalled_items": ["Egg", "", "seven apples"]})).json()
    assert [d["correct"] for d in r["details"]] == [True, False, False] and r["details"][1]["recalled"] is None

    assert (await app.http.delete(f"/api/loci/{sid}")).status_code == 200
    assert await due_ids(app) == [] and await app.one("SELECT COUNT(*) FROM captures") == 0


async def test_item_matching():
    assert same_item("The Eiffel Tower", "eifel tower")
    assert not same_item("chapter 12", "chapter 13") and not same_item("milk", "bread")


async def test_reminder_keys_are_made_once_and_sign_correctly(app, monkeypatch):
    for name in ("VAPID_PRIVATE_KEY", "VAPID_PUBLIC_KEY"):
        monkeypatch.setattr(settings, name, "")
    await push.load_vapid_keys(app.pool)
    made = push.ensure_vapid_keys()
    settings.VAPID_PRIVATE_KEY = settings.VAPID_PUBLIC_KEY = ""
    await push.load_vapid_keys(app.pool)  # a restart
    assert push.ensure_vapid_keys() == made

    sent, accepted = {}, requests.Response()
    accepted.status_code = 201
    monkeypatch.setattr("requests.post", lambda url, **kw: sent.update(kw, url=url) or accepted)
    device = {"p256dh": push._new_keys()[1], "auth": base64.urlsafe_b64encode(b"a" * 16).decode()}
    assert push.send_push_notification({"endpoint": "https://push.example/x", "keys": device}, "Hi", "There")
    header = {k.lower(): v for k, v in sent["headers"].items()}["authorization"]
    token, key = header.removeprefix("vapid t=").split(",k=")
    assert key == made[1]
    from py_vapid import Vapid
    assert Vapid.verify(header)


# -- reminders ----------------------------------------------------------------------

async def test_reminder_once_a_day_and_only_when_useful(app, monkeypatch):
    sent = []
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "x")
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "x")
    monkeypatch.setattr(notification_service, "send_push_notification", lambda info, *a: sent.append(a) or True)
    service = NotificationService(app.pool)
    await app.run("INSERT INTO notification_settings (review_reminder_time, timezone) VALUES ('00:00', 'Asia/Tokyo')")
    assert await service.send_due_reminder() == 0  # nobody subscribed
    await app.run("INSERT INTO notification_subscriptions (endpoint, p256dh_key, auth_key) VALUES ('https://e', 'k', 'a')")
    await capture(app, "- Paris is the capital")
    await app.run("UPDATE notification_settings SET review_reminder_time = '24:00'")
    assert await service.send_due_reminder() == 0  # too early
    await app.run("UPDATE notification_settings SET review_reminder_time = '00:00'")
    assert await service.send_due_reminder() == 1
    assert await service.send_due_reminder() == 0
    assert "1 question is ready" in sent[0][1]


async def test_only_dead_subscriptions_are_removed(app, monkeypatch):
    await app.run("INSERT INTO notification_subscriptions (endpoint, p256dh_key, auth_key) VALUES ('https://e', 'k', 'a')")
    service = NotificationService(app.pool)
    monkeypatch.setattr(notification_service, "send_push_notification", lambda *a: False)
    assert await service.send_test_notification() == 0
    assert await service.has_active_subscription()

    def gone(*a):
        raise push.SubscriptionGone()
    monkeypatch.setattr(notification_service, "send_push_notification", gone)
    await service.send_test_notification()
    assert not await service.has_active_subscription()


# -- documents and export --------------------------------------------------------------

async def test_pdf_upload(app):
    from reportlab.pdfgen import canvas
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.drawString(50, 700, "- Mitochondria make most of the ATP that a cell needs")
    pdf.save()
    r = await app.http.post("/api/captures/file", files={"file": ("cells.pdf", buffer.getvalue())})
    assert r.status_code == 200 and r.json()["facts_count"] == 1, r.text
    assert await app.one("SELECT source_type FROM captures") == "pdf"
    for bad in (b"%PDF-broken", b"\xff\xfe\x00\x01"):
        assert (await app.http.post("/api/captures/file", files={"file": ("x.pdf", bad)})).status_code == 422


async def test_link_helpers():
    assert youtube_id("https://youtu.be/abc?t=3") == youtube_id("https://www.youtube.com/watch?v=abc&x=1") == "abc"
    assert youtube_id("https://youtube.com/shorts/abc") == "abc" and youtube_id("https://evil.com/watch?v=abc") is None
    for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "::1", "::ffff:127.0.0.1", "fe80::1%en0"):
        assert _is_ip_blocked(ip), ip
    assert not _is_ip_blocked("8.8.8.8")
    title, text = extract_text_from_html(
        "<title>T</title><nav>menu</nav><article>short</article>"
        "<article><p>One <b>bold</b> sentence that stays whole here.</p><p>Second paragraph.</p></article>")
    assert title == "T" and text == "One bold sentence that stays whole here.\nSecond paragraph."


async def test_private_links_are_refused(app):
    r = await app.http.post("/api/captures/url", json={"url": "http://127.0.0.1:5432/"})
    assert r.status_code == 422 and "private" in r.json()["detail"]


async def test_split_text():
    assert split_text("One. Two. Three.", 9) == ["One.\nTwo.", "Three."]
    assert all(len(p) <= 10 for p in split_text("x" * 35, 10))
    assert split_text("  \n ", 10) == []


async def test_export(app):
    await capture(app, "- Paris is the capital", tags=["geo"])
    await capture(app, "- =SUM(A1) is a formula")
    await app.http.post("/api/loci/create", json={"title": "Shop", "items": ["a", "b", "c"]})
    data = json.loads((await app.http.get("/api/captures/export/json")).text)
    assert data["captures"][0]["facts"][0]["questions"][0]["answer"] == "Paris is the capital"
    assert data["memory_palaces"][0]["items"] == ["a", "b", "c"]
    text = (await app.http.get("/api/captures/export/csv")).text
    assert "Paris is the capital" in text and "'=SUM(A1)" in text


# -- access ----------------------------------------------------------------------------

async def test_api_key(app, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY", "s3cret/+ü")
    assert (await app.http.get("/api/stats/dashboard")).status_code == 401
    ok = {"Authorization": "Bearer s3cret/+ü".encode()}
    assert (await app.http.get("/api/stats/dashboard", headers={"Authorization": b"Bearer nope"})).status_code == 401
    monkeypatch.setattr(settings, "API_KEY", "s3cret")
    ok = {"Authorization": "Bearer s3cret"}
    assert (await app.http.get("/api/stats/dashboard", headers=ok)).status_code == 200


def _close_code(headers=None, protocols=None):
    # No lifespan: the socket is refused before it needs any resource.
    with pytest.raises(WebSocketDisconnect) as e:
        with TestClient(main.app).websocket_connect("/ws/voice", subprotocols=protocols, headers=headers or {}):
            pass
    return e.value.code


async def test_voice_socket_access(app, monkeypatch):
    monkeypatch.setattr(settings, "DEEPGRAM_ENABLED", False)  # 4001 = let in, but voice is off
    check = asyncio.to_thread
    assert await check(_close_code) == 4001
    assert await check(_close_code, {"origin": "https://evil.example"}) == 1008
    assert await check(_close_code, {"origin": "http://localhost:3000"}) == 4001
    monkeypatch.setattr(settings, "API_KEY", "s3cret/+")
    key = base64.urlsafe_b64encode(b"s3cret/+").decode().rstrip("=")
    assert await check(_close_code) == 1008
    assert await check(_close_code, None, ["recall", "key.bad"]) == 1008
    assert await check(_close_code, None, ["recall", f"key.{key}"]) == 4001


# -- voice keeps what was said ------------------------------------------------------------

async def test_voice_leftovers(app):
    from services.voice_service import UnifiedVoiceSession, VoiceSessionManager
    manager = VoiceSessionManager(app.pool, None, app.state.scheduler)
    session = UnifiedVoiceSession(transcript_buffer="Today I learned\n- Paris is the capital of France")
    assert (await manager.save_leftover(session))["facts_count"] == 1
    assert session.transcript_buffer == ""
    session = UnifiedVoiceSession(transcript_buffer="okay well thanks so much bye now")
    assert await manager.save_leftover(session) is None
    # Explaining something to the tutor is practice, not a note to keep.
    session = UnifiedVoiceSession(transcript_buffer="So the way it works is\n- Rome is the capital of Italy")
    assert await manager.save_leftover(session) is None
    assert await app.one("SELECT COUNT(*) FROM captures") == 1


@pytest.mark.parametrize("help_given, score, rating", [
    ("none", "correct", 3), ("hint", "correct", 2), ("answer", "wrong", 1),
])
async def test_voice_grade_counts_help(app, help_given, score, rating):
    from services.voice_service import UnifiedVoiceSession, VoiceSessionManager
    await capture(app, "- Paris is the capital\n- Water boils at 100")
    manager = VoiceSessionManager(app.pool, None, app.state.scheduler)
    session = UnifiedVoiceSession()
    await manager.handle_function_call(session, "start_review_session", {"recent_only": False})
    qid = session.review_current_question_id
    r = json.loads(await manager.handle_function_call(session, "evaluate_answer", {
        "question_id": qid, "user_answer": "Paris", "help_given": help_given}))
    row = await app.pool.fetchrow("SELECT rating, attempts, hint_used FROM review_logs")
    assert (r["score"], row["rating"]) == (score, rating)
    assert row["hint_used"] is (help_given != "none")
    assert r["next_question"]["question_id"] != qid and session.reviewed_count == 1


async def test_voice_call_reviews_against_the_database(app, monkeypatch):
    """A whole call through the tutor's own tools: quiz, correction, grade, save."""
    from services.tutor_call import TutorCall
    from services.voice_service import UnifiedVoiceSession, VoiceSessionManager
    await capture(app, "- Paris is the capital\n- Water boils at 100")
    manager = VoiceSessionManager(app.pool, None, app.state.scheduler)
    session, events = UnifiedVoiceSession(), []

    async def send(event):
        events.append(event)
    call = TutorCall(manager, session, send, None)
    assert "Ask the first one" in await call._use_tool("start_review", "{}")
    assert call.question["answer"] in ("Paris is the capital", "Water boils at 100")
    call.answer, call.corrected = ["it is", "Paris"], True  # the tutor had to cut in
    assert "next question is open" in await call._use_tool("finish_question", '{"help_given": "none"}')
    await call._wait_for_grades()
    assert await app.one("SELECT rating || ':' || user_answer FROM review_logs") == "2:it is Paris"
    assert "last question" in await call._use_tool("skip_question", "{}")
    assert call.question is None and await app.one("SELECT COUNT(*) FROM review_logs") == 1
    session.transcript_buffer = "- Rome is the capital of Italy"
    assert "Facts: 1" in await call._use_tool("save_notes", "{}")
    assert "Found something" in await call._use_tool("search_notes", '{"query": "Rome is"}')
    assert "Rome is the capital of Italy" in call.found
    names = [e["name"] for e in events]
    assert names[0] == "start_review_session" and sorted(names[1:3]) == ["grade_answer", "next_question"]


async def _answer(app, question_id, text="x", rating=None, **more):
    await app.http.post("/api/reviews/evaluate", json={"question_id": question_id, "user_answer": text})
    if rating:
        r = await app.http.post("/api/reviews/rate", json={"question_id": question_id, "rating": rating, **more})
        assert r.status_code == 200


async def _age_mixups(app, hours):
    await app.one("UPDATE mixups SET last_seen_at = last_seen_at - make_interval(hours => $1) RETURNING 1", hours)


async def test_a_mixup_is_fixed_only_by_a_later_unaided_answer(app):
    from models.review_models import AnswerEvaluation, Mixup
    await capture(app, "- Paris is the capital")
    qid = str(await app.one("SELECT id FROM questions"))
    right = app.ai.evaluation
    wrong = AnswerEvaluation(score="wrong", feedback="No.", suggested_rating=1,
                             mixup=Mixup(said="Lyon is the capital.", correction="Paris is the capital."))
    app.ai.evaluation = wrong
    await _answer(app, qid)
    await _answer(app, qid)  # a second try right away is the same mix-up, not a second one
    mixups = (await app.http.get("/api/memory/mixups")).json()
    assert [(m["said"], m["times_seen"], m["resolved_at"]) for m in mixups] == [("Lyon is the capital.", 1, None)]

    app.ai.evaluation = right
    await _answer(app, qid, rating=3)  # minutes later: repeating is not knowing
    assert "Lyon" in app.ai.earlier_mixup
    assert await app.one("SELECT resolved_at FROM mixups") is None
    await _age_mixups(app, 24)
    await _answer(app, qid, rating=3, hint_used=True)
    assert await app.one("SELECT resolved_at FROM mixups") is None
    await _answer(app, qid, rating=3)
    assert await app.one("SELECT resolved_at FROM mixups") is not None

    app.ai.evaluation = wrong  # and it can come back
    await _answer(app, qid)
    assert await app.one("SELECT times_seen || '/' || (resolved_at IS NULL) FROM mixups") == "2/true"


async def _finished_call(app, lines, corrections=()):
    from services.voice_service import UnifiedVoiceSession, VoiceSessionManager
    manager, session = VoiceSessionManager(app.pool, None, app.state.scheduler), UnifiedVoiceSession()
    session.lines.extend(lines)
    session.corrections.extend(corrections)
    await manager.log_session(session)
    return manager.learner, session.session_id


LONG_CALL = [["tutor", "Hi."], ["learner", "Glycolysis happens inside the mitochondria and it makes nearly all of the "
                                           "energy a cell needs, I think that is right."]]


async def test_a_call_is_remembered_for_the_next_one(app, monkeypatch):
    from models.voice_models import CallMemory, CallMixup
    seen = []

    async def remember(client, call, corrected, known):
        seen.append((call, corrected, known))
        return memory
    monkeypatch.setattr(llm, "remember_call", remember)
    memory = CallMemory(summary="They practised how cells make energy.", next_step="where glycolysis happens", fixed=[],
                        mixups=[CallMixup(said="Glycolysis is in the mitochondria.",
                                          correction="It is in the cytoplasm.", known_index=None)])
    learner, call_id = await _finished_call(app, LONG_CALL, ["They said: a | Corrected to: b"])
    assert await learner.remember_call(call_id) and not await learner.remember_call(call_id)  # read once
    assert "learner: Glycolysis" in seen[0][0] and seen[0][1] == ["They said: a | Corrected to: b"]
    recalled = await learner.recall()
    assert recalled["last_call"].startswith("today. They practised") and "where glycolysis" in recalled["last_call"]
    assert "cytoplasm" in recalled["mixups"][0]

    # The same confusion a day later counts up; explaining it right the day after that fixes it.
    await _age_mixups(app, 24)
    memory = CallMemory(summary="Again.", next_step="", fixed=[0], mixups=[
        CallMixup(said="x", correction="y", known_index=0), CallMixup(said="x", correction="y", known_index=99)])
    learner, call_id = await _finished_call(app, LONG_CALL)
    await learner.remember_call(call_id)
    assert await app.one("SELECT times_seen FROM mixups WHERE said LIKE 'Glyc%'") == 2
    assert await app.one("SELECT COUNT(*) FROM mixups WHERE resolved_at IS NOT NULL") == 0
    await _age_mixups(app, 24)
    known = [k["said"] for k in await learner.list_mixups()]
    memory = CallMemory(summary="Fixed.", next_step="", fixed=[0, 1, 7], mixups=[])
    learner, call_id = await _finished_call(app, LONG_CALL)
    await learner.remember_call(call_id)
    assert len(known) == 2 and (await learner.recall())["mixups"] == []

    # Forgetting a call removes the words but not the minutes used.
    last = (await app.http.get("/api/voice/last-call")).json()
    assert last["summary"] == "Fixed."
    assert (await app.http.delete(f"/api/voice/calls/{last['id']}")).status_code == 200
    assert (await app.http.get("/api/voice/last-call")).json()["summary"] == "Again."
    assert await app.one("SELECT COUNT(*) FROM voice_sessions") == 3
    from services.export_service import export_json
    exported = json.loads(await export_json(app.pool))
    assert len(exported["mixups"]) == 2 and exported["voice_calls"][0]["transcript"][0] == ["tutor", "Hi."]


async def test_a_question_finds_notes_that_share_only_some_words(app):
    from core.db_queries import search_memory
    await capture(app, "- Glycolysis splits sugar in the cytoplasm")
    vector = [0.0] * 1536
    vector[0] = 1.0
    question = "Where in a cell is sugar being split?"
    close = [0.25, (1 - 0.25 ** 2) ** 0.5] + [0.0] * 1534   # a little alike
    far = [0.0, 1.0] + [0.0] * 1534
    for stored, expected in ((close, True), (far, False)):
        await app.run("UPDATE extracted_points SET embedding = $1", stored)
        await app.run("UPDATE capture_chunks SET embedding = $1", stored)
        assert bool(await search_memory(app.pool, vector, question, min_similarity=0.3)) is expected
    assert await search_memory(app.pool, vector, "glycolysis sugar", min_similarity=0.3)  # every word: always


async def test_call_memory_survives_an_ai_outage(app, monkeypatch):
    calls = []

    async def down(*args):
        calls.append(1)
        raise RuntimeError("offline")
    monkeypatch.setattr(llm, "remember_call", down)
    learner, call_id = await _finished_call(app, LONG_CALL)
    with pytest.raises(RuntimeError):
        await learner.remember_call(call_id)
    await app.one("UPDATE voice_sessions SET ended_at = NOW() - INTERVAL '5 minutes' RETURNING 1")
    for _ in range(5):
        try:
            await learner.catch_up()
        except RuntimeError:
            pass
    assert len(calls) == 3  # tried again, but not forever
    short, short_id = await _finished_call(app, [["learner", "Hi, bye."]])
    assert not await short.remember_call(short_id) and len(calls) == 3  # nothing to remember costs nothing
    assert (await short.recall()) == {"last_call": None, "mixups": []}


async def test_voice_skip_does_not_rate(app):
    from services.voice_service import UnifiedVoiceSession, VoiceSessionManager
    await capture(app, "- Paris is the capital\n- Water boils at 100")
    manager = VoiceSessionManager(app.pool, None, app.state.scheduler)
    session = UnifiedVoiceSession()
    first = json.loads(await manager.handle_function_call(session, "start_review_session", {"recent_only": False}))
    await manager.handle_function_call(session, "next_question", {})
    assert await app.one("SELECT COUNT(*) FROM review_logs") == 0
    assert first["first_question"]["question_id"] in await due_ids(app)
    qid = session.review_current_question_id
    await manager.handle_function_call(session, "evaluate_answer", {"question_id": qid, "user_answer": "hot"})
    assert await app.one("SELECT source || ':' || user_answer FROM review_logs") == "voice:hot"
    context = await manager.get_user_context()
    assert context["streak_days"] == 1


def test_api_key_must_survive_an_http_header():
    base = {"DATABASE_URL": "postgresql://x", "OPENAI_API_KEY": "x"}
    assert type(settings)(**base, API_KEY=" a-key/1 ").API_KEY == "a-key/1"
    with pytest.raises(ValueError):
        type(settings)(**base, API_KEY="t\u00ebst")
