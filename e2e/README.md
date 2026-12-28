# ReCall E2E suite

Playwright-driven end-to-end tests. Assertions go against **Postgres rows**, not
just HTTP status codes — the question these answer is "did the system store what
the user actually said, and nothing it invented?"

See [`../docs/E2E_TEST_PLAN.md`](../docs/E2E_TEST_PLAN.md) for the full test-case
catalogue and [`../docs/E2E_FINDINGS.md`](../docs/E2E_FINDINGS.md) for what the
suite has caught.

## Prerequisites

Both servers must already be running:

```bash
# backend
cd ../backend && .venv/bin/uvicorn main:app --host 127.0.0.1 --port 8001

# frontend
cd ../frontend && NEXT_PUBLIC_API_URL=http://localhost:8001 npm run dev
```

`psql` must reach the database on localhost without a password prompt.

**Use a copy of your database.** The suite creates and deletes data, and by default it
uses `recall_mvp`. Run the backend against a copy and pass the same name to the suite:

```bash
createdb recall_e2e && pg_dump recall_mvp | psql -q recall_e2e
PGDATABASE=recall_e2e npx playwright test
```

## Running

```bash
npm install
npx playwright test                        # everything (~11 min)
npx playwright test tests/a-capture.spec.js   # one suite
npx playwright test -g "L14"                  # one case
npx playwright show-report                    # HTML report after a run
```

## Suites

| File | Covers |
|---|---|
| `a-capture.spec.js` | text capture: ground truth, hallucination traps, boundaries, unicode, XSS, SQLi, prompt injection |
| `b-features.spec.js` | URL/SSRF, review + FSRS, RAG grounding + citations, teach, loci, gym, question bank, graph, reflections |
| `c-voice.spec.js` | voice agent driven with **real synthetic speech** through Chrome's fake mic |
| `d-ui.spec.js` | all 14 routes, console/network errors, mobile overflow, theme, history, double-submit, WebGL fallback |

## Voice fixtures

`c-voice.spec.js` feeds Chrome a WAV file as the microphone
(`--use-file-for-fake-audio-capture`), so Deepgram receives genuine audio.

```bash
./fixtures/make-audio.sh    # regenerate (macOS `say` + `afconvert`)
```

Voice cases call Deepgram and OpenAI for real and cost money per run.

## Notes

- The suite runs **serially** (`workers: 1`). It asserts on shared DB state, and
  parallel runs trip the app's own rate limits.
- `helpers.js` absorbs 429s by waiting out the 60s window, so the app's rate
  limiting doesn't surface as a false product failure. Pass `retryOn429: false`
  when the 429 itself is what you're testing.
- LLM-quality assertions check for presence/absence of key claims, never exact
  wording, so benign rephrasing doesn't cause flakes.
- Each suite cleans up the captures it creates.
