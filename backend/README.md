# ReCall backend

FastAPI, asyncpg with plain SQL, Postgres with pgvector. Setup is in
[QUICKSTART.md](../QUICKSTART.md). Endpoints: <http://localhost:8000/docs> while it runs
(without an `API_KEY`).

| Path | What |
|---|---|
| `main.py`, `config.py` | App start-up and settings |
| `migrations/`, `migrate.py` | Numbered SQL files, applied in order, once each. Never edit an applied file; add a new one |
| `routers/` | HTTP and WebSocket endpoints |
| `services/` | What the app does. `capture_service` saves then processes, `memory_service` handles repeats and contradictions, `background` runs retries, reminders and the nightly tidy-up |
| `core/llm.py` | Every AI call. Each is logged to `llm_calls` with its speed and tokens |
| `core/fsrs_engine.py` | Review scheduling |
| `prompts/` | What the AI is told |

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                             # seconds; fake AI, a temporary database
.venv/bin/python tests/live_model_check.py   # about 90 small paid calls to the real model
```

Run the second one after changing a prompt or a model: the ordinary tests cannot tell
whether the AI still answers well. On GitHub it is the manual "AI check" workflow, which
needs an `OPENAI_API_KEY` repository secret.
