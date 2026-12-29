# Quick start

You need Python 3.11+, Node 20+, Postgres 16+ with [pgvector](https://github.com/pgvector/pgvector),
and an OpenAI API key.

## Install

```bash
createdb recall_mvp

cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then set DATABASE_URL and OPENAI_API_KEY
cd ../frontend
npm install
```

On Windows, use `.venv\Scripts\` instead of `.venv/bin/`.

## Run

Two terminals:

```bash
cd backend  && .venv/bin/uvicorn main:app --port 8000
cd frontend && npm run dev
```

Open <http://localhost:3000>. The first start creates the tables. Keep the backend running
if you want automatic retries, reminders and the nightly tidy-up.

## Update

Back up first, then pull and restart. Database changes are applied when the backend starts.

```bash
pg_dump -Fc recall_mvp > ~/recall-backup.dump      # restore: pg_restore --clean -d recall_mvp ~/recall-backup.dump
```

`backend/migrate.py --status` shows which changes are applied. Set `MIGRATE_ON_START=false`
to apply them yourself with `migrate.py`.

## Optional settings (`backend/.env`)

| Setting | For |
|---|---|
| `TIMEZONE` | When your day starts, e.g. `Europe/London`. Default: the database's time zone |
| `DEEPGRAM_API_KEY`, `DEEPGRAM_ENABLED=true` | Voice agent and read-aloud |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | Reminders in the browser |
| `API_KEY` | Needed if anything but your own computer can reach the backend. Enter the same key under Settings → Server access, in the extension and in the MCP settings |
| `MAX_AI_TOKENS_PER_DAY`, `MAX_SPOKEN_CHARS_PER_DAY` | Daily limits on what costs money (0 = none) |
| `ALLOWED_ORIGINS` | Web addresses the app is opened from, if not `localhost:3000` |

To use ReCall from anywhere, see [PUBLISHING.md](PUBLISHING.md).

If the backend is not on `localhost:8000`, set `NEXT_PUBLIC_API_URL` for the frontend
before `npm run dev` or `npm run build`.

## When something is wrong

- **"Can't reach the server"**: the backend is not running, or not on port 8000.
- **"This server needs an API key"**: `API_KEY` is set; enter it in Settings.
- **"Not processed yet" on a capture**: the AI was unavailable. The text is saved and is
  retried automatically; "Try again now" on the capture does it at once.
- **`type "vector" does not exist`**: pgvector is not installed for the Postgres version you run.
- **A model was retired**: change `LLM_MODEL_MAIN` / `LLM_MODEL_FAST` in `.env`, then run
  `backend/tests/live_model_check.py` to see whether the new one is good enough.
