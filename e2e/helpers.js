const { execFileSync } = require("child_process");

const API = process.env.API_BASE || "http://127.0.0.1:8001";
const DB = process.env.PGDATABASE || "recall_mvp";

// Unit-separator glyph — will not occur in captured text.
const SEP = "␟";

/** Run a query against Postgres and return rows as arrays of column strings. */
function sql(query) {
  const out = execFileSync(
    "psql",
    ["-h", "localhost", "-d", DB, "-tA", "-F", SEP, "-c", query],
    { encoding: "utf8", maxBuffer: 32 * 1024 * 1024 }
  );
  return out
    .split("\n")
    .filter((l) => l.length > 0)
    .map((l) => l.split(SEP));
}

/** First column of first row, as a string (or null). */
function sqlValue(query) {
  const rows = sql(query);
  return rows.length ? rows[0][0] : null;
}

function sqlInt(query) {
  const v = sqlValue(query);
  return v === null || v === "" ? null : parseInt(v, 10);
}

function esc(s) {
  return String(s).replace(/'/g, "''");
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * Raw HTTP against the API, bypassing the UI.
 *
 * The API rate-limits several paths to 10 requests / 60s per (ip, path). A test
 * suite naturally fires faster than a human, so by default we absorb 429s by
 * waiting out the window rather than reporting them as product failures. Pass
 * `retryOn429: false` when the 429 itself is what is under test.
 */
async function api(method, path, body, { expectOk = false, retryOn429 = true } = {}) {
  let attempt = 0;
  for (;;) {
    const res = await fetch(API + path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let json;
    try {
      json = JSON.parse(text);
    } catch {
      json = { _raw: text.slice(0, 300) };
    }

    if (res.status === 429 && retryOn429 && attempt < 6) {
      attempt += 1;
      await sleep(11_000); // sliding 60s window / 10 slots, plus slack
      continue;
    }
    if (expectOk && !res.ok) {
      throw new Error(`${method} ${path} -> ${res.status}: ${text.slice(0, 300)}`);
    }
    return { status: res.status, body: json };
  }
}

/** Create a capture and return { captureId, facts: [{content, content_type}] }. */
async function capture(rawText, extra = {}) {
  const { status, body } = await api("POST", "/api/captures/", {
    raw_text: rawText,
    source_type: "text",
    ...extra,
  });
  const id = body && body.capture_id;
  const facts =
    id && id.length
      ? sql(
          "SELECT content, content_type FROM extracted_points WHERE capture_id='" +
            esc(id) +
            "' ORDER BY created_at"
        ).map(([content, content_type]) => ({ content, content_type }))
      : [];
  // NB: the response body has its own `status` field (complete|no_facts|
  // extraction_failed), so the HTTP code is exposed separately as httpStatus.
  return Object.assign({ httpStatus: status, facts }, body);
}

/** Normalised text of all facts, for substring matching. */
function factsText(facts) {
  return facts.map((f) => f.content).join(" | ").toLowerCase();
}

/**
 * LLM-tolerant check: does the fact set mention this claim?
 * Any one of `terms` matching counts as present.
 */
function mentions(facts, ...terms) {
  const hay = factsText(facts);
  return terms.some((t) => hay.includes(String(t).toLowerCase()));
}

function deleteCapture(id) {
  if (id) sql("DELETE FROM captures WHERE id='" + esc(id) + "'");
}

/** Collect console errors, page errors and failed API requests for a page. */
function watchPage(page) {
  const consoleErrors = [];
  const pageErrors = [];
  const failedRequests = [];
  page.on("console", (m) => {
    if (m.type() === "error") consoleErrors.push(m.text());
  });
  page.on("pageerror", (e) => pageErrors.push(String(e)));
  page.on("response", (r) => {
    if (r.status() >= 400 && r.url().includes("/api/")) {
      failedRequests.push(r.status() + " " + r.request().method() + " " + r.url());
    }
  });
  return { consoleErrors, pageErrors, failedRequests };
}

module.exports = {
  API, sql, sqlValue, sqlInt, esc, api, capture,
  factsText, mentions, deleteCapture, watchPage,
};
