"""What a stranger meets when ReCall is published, and the daily limits."""
import asyncio
import base64
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import main
from config import settings
from core import auth, budget, llm
from services.learner_memory import LearnerMemory
from tests.test_app import app, capture, database  # noqa: F401  (fixtures)

pytestmark = pytest.mark.asyncio(loop_scope="module")

KEY = "k" * 40
RIGHT = {"Authorization": f"Bearer {KEY}"}
WRONG = {"Authorization": "Bearer guess"}
PAGE = "https://recall.example"


def _settings(**changes):
    base = {"DATABASE_URL": "postgresql://x", "OPENAI_API_KEY": "x", "RENDER": "", "ENV": "production",
            "API_KEY": KEY, "ALLOWED_ORIGINS": PAGE}
    return type(settings)(_env_file=None, **{**base, **changes})


@pytest.fixture
def online(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "API_KEY", KEY)
    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", PAGE)
    monkeypatch.setattr(auth, "_wrong_keys", {})


@pytest.fixture
def counting(app):  # noqa: F811
    budget.start(app.pool)
    yield
    budget.start(None)


async def _written():
    await asyncio.gather(*budget._writes)


@pytest.mark.parametrize("bad", [
    {"API_KEY": ""}, {"API_KEY": "short"}, {"ALLOWED_ORIGINS": ""}, {"ALLOWED_ORIGINS": "*"},
    {"ALLOWED_ORIGINS": "http://recall.example"}, {"ALLOWED_ORIGINS": "https://*.example"},
    {"ENV": "development", "RENDER": "true", "API_KEY": ""},
])
async def test_does_not_start_unsafe_online(bad):
    with pytest.raises(ValueError):
        _settings(**bad)


async def test_starts_when_safe():
    assert _settings(ALLOWED_ORIGINS=PAGE + "/").allowed_origins == [PAGE]
    assert not _settings(ENV="development", API_KEY="", ALLOWED_ORIGINS="").online


async def test_neon_address_is_made_usable():
    url = _settings(DATABASE_URL="postgresql://u:p-pooler.x@ep-a-pooler.c.aws.neon.tech/db?sslmode=require&channel_binding=require").DATABASE_URL
    assert url == "postgresql://u:p-pooler.x@ep-a.c.aws.neon.tech/db?sslmode=require"
    other = "postgresql://localhost/db?channel_binding=x"
    assert _settings(DATABASE_URL=other).DATABASE_URL == other


async def test_every_address_needs_the_password(app, online):  # noqa: F811
    for path in ("/", "/docs", "/openapi.json", "/redoc", "/api/captures/", "/api/captures/export/csv", "/nothing-here"):
        assert (await app.http.get(path)).status_code == 401, path
    assert (await app.http.get("/api/stats/dashboard", headers=RIGHT)).status_code == 200
    health = await app.http.get("/healthz")
    assert (health.status_code, health.text) == (200, "ok")


async def test_a_strangers_upload_is_never_read(online):
    async def receive():
        raise AssertionError("the body was read")
    sent = []

    async def send(message):
        sent.append(message)
    scope = {"type": "http", "method": "POST", "path": "/api/captures/upload", "raw_path": b"/", "query_string": b"",
             "headers": [(b"content-length", b"9999999999")], "client": ("1.1.1.1", 1), "http_version": "1.1", "scheme": "http"}
    await main.app(scope, receive, send)
    assert sent[0]["status"] == 401


async def test_only_the_web_page_may_read_answers(app, online):  # noqa: F811
    ours = await app.http.get("/", headers={"Origin": "http://localhost:3000"})
    assert ours.status_code == 401
    assert ours.headers["access-control-allow-origin"] == "http://localhost:3000"  # refusals are readable
    assert "access-control-allow-origin" not in (await app.http.get("/", headers={"Origin": "https://evil.example"})).headers


async def test_guessing_is_blocked_per_visitor(app, online):  # noqa: F811
    guesser, owner = {"CF-Connecting-IP": "6.6.6.6"}, {"CF-Connecting-IP": "7.7.7.7"}
    for _ in range(auth.MAX_WRONG_KEYS + 5):  # opening the page without a key is not a guess
        assert (await app.http.get("/", headers=guesser)).status_code == 401
    for n in range(auth.MAX_WRONG_KEYS):
        # Claiming to be someone else in X-Forwarded-For does not help.
        assert (await app.http.get("/", headers={**WRONG, **guesser, "X-Forwarded-For": f"1.1.1.{n}"})).status_code == 401
    assert (await app.http.get("/", headers={**RIGHT, **guesser})).status_code == 429
    assert (await app.http.get("/", headers={**RIGHT, **owner})).status_code == 200
    auth._wrong_keys["6.6.6.6"] = [t - auth.BLOCK_SECONDS for t in auth._wrong_keys["6.6.6.6"]]
    assert (await app.http.get("/", headers={**RIGHT, **guesser})).status_code == 200


async def test_guessing_through_the_voice_connection_counts_too(online, monkeypatch):
    monkeypatch.setattr(settings, "DEEPGRAM_ENABLED", False)  # 4001 = let in, but voice is off

    def close_code(key, origin=PAGE):
        protocol = "key." + base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
        with pytest.raises(WebSocketDisconnect) as e:
            with TestClient(main.app).websocket_connect("/ws/voice", subprotocols=["recall", protocol], headers={"origin": origin}):
                pass
        return e.value.code

    def attack():
        assert close_code(KEY) == 4001
        assert close_code(KEY, "https://evil.example") == 1008
        for _ in range(auth.MAX_WRONG_KEYS):
            assert close_code("guess") == 1008
        assert close_code(KEY) == 1008
    await asyncio.to_thread(attack)


async def test_ai_stops_at_the_daily_limit(app, counting, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "MAX_AI_TOKENS_PER_DAY", 100)
    usage = SimpleNamespace(input_tokens=60, output_tokens=0)
    await budget.check(budget.AI_TOKENS)
    budget.add(budget.AI_TOKENS, usage.input_tokens)
    budget.add(budget.AI_TOKENS, usage.input_tokens)
    await _written()
    with pytest.raises(budget.BudgetExceeded):  # the AI (None here) is never reached
        await llm._call(None, "x", "x", "x", 0, 10)
    await app.run("UPDATE daily_usage SET day = day - 1")  # a new day
    await budget.check(budget.AI_TOKENS)


async def test_notes_wait_for_tomorrow_at_the_limit(app, counting, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "MAX_AI_TOKENS_PER_DAY", 1)
    budget.add(budget.AI_TOKENS, 1)
    await _written()
    app.ai.down.add("extract")
    result = await capture(app, "- Water boils at 100 degrees")
    assert "tomorrow" in result["message"]
    assert await app.one("SELECT attempts = 0 AND next_retry_at::date = CURRENT_DATE + 1 FROM captures")


async def test_a_finished_call_waits_for_tomorrow_at_the_limit(app, counting, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "MAX_AI_TOKENS_PER_DAY", 1)
    budget.add(budget.AI_TOKENS, 1)
    await _written()
    call = await app.one("""
        INSERT INTO voice_sessions (mode, transcript, ended_at)
        VALUES ('tutor', '{"lines": [], "corrections": []}', NOW() - INTERVAL '1 hour') RETURNING id""")
    await LearnerMemory(app.pool, None).catch_up()
    assert await app.one("SELECT memory_attempts FROM voice_sessions WHERE id = $1", call) == 0


async def test_read_aloud_limit(app, counting, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "MAX_SPOKEN_CHARS_PER_DAY", 5)
    monkeypatch.setattr(settings, "DEEPGRAM_ENABLED", True)
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "x")
    budget.add(budget.SPOKEN, 5)
    await _written()
    r = await app.http.post("/api/voice/tts", json={"text": "hello"})
    assert r.status_code == 429 and "limit" in r.json()["detail"]
