const { test, expect, chromium } = require("@playwright/test");
const path = require("path");
const H = require("../helpers");

const WAV = (name) => path.join(__dirname, "..", "fixtures", "wav", `${name}.wav`);

/**
 * Launch a browser whose microphone is a WAV file, drive a full voice session,
 * and return everything observable: transcript text, function calls seen on the
 * wire, and the capture rows that appeared in the DB during the session.
 *
 * Chrome loops the fake audio file, so sessions are time-boxed rather than
 * run to end-of-file.
 */
async function runVoiceSession(wavName, { seconds = 45, endSession = true } = {}) {
  const sinceIso = new Date(Date.now() - 2000).toISOString();
  const browser = await chromium.launch({
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
      `--use-file-for-fake-audio-capture=${WAV(wavName)}%noloop`,
      "--autoplay-policy=no-user-gesture-required",
      "--use-gl=swiftshader",
      "--enable-unsafe-swiftshader",
    ],
  });
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const page = await ctx.newPage();

  const wsFrames = [];
  page.on("websocket", (ws) => {
    ws.on("framereceived", (f) => {
      if (typeof f.payload === "string") wsFrames.push(f.payload);
    });
  });
  const consoleErrors = [];
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));

  await page.goto("http://localhost:3000/voice");
  await page.getByRole("button", { name: "Start Conversation" }).click();

  // Wait for the session to go live.
  await page.getByRole("button", { name: /End Session|Connecting/ }).waitFor({ timeout: 30_000 });
  await page.waitForTimeout(seconds * 1000);

  let transcriptText = "";
  try {
    transcriptText = await page.evaluate(() => document.body.innerText);
  } catch {}

  if (endSession) {
    const endBtn = page.getByRole("button", { name: "End Session" });
    if (await endBtn.count()) {
      await endBtn.click().catch(() => {});
    }
    // Give the server time to flush any remaining transcript into a capture.
    await page.waitForTimeout(12_000);
  }

  await browser.close();

  const captures = H.sql(
    "SELECT id, source_type, raw_text FROM captures WHERE created_at > '" +
      sinceIso +
      "' ORDER BY created_at"
  ).map(([id, source_type, raw_text]) => ({ id, source_type, raw_text }));

  const facts = captures.flatMap((c) =>
    H.sql(
      "SELECT content FROM extracted_points WHERE capture_id='" + c.id + "'"
    ).map(([content]) => ({ content }))
  );

  return { captures, facts, transcriptText, wsFrames, consoleErrors };
}

function cleanup(captures) {
  for (const c of captures) H.deleteCapture(c.id);
}

// ------------------------------------------------------------------ L01/L02
test("L01-L02 voice WebSocket connects and Deepgram applies settings", async () => {
  const browser = await chromium.launch({
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
      "--use-gl=swiftshader",
      "--enable-unsafe-swiftshader",
    ],
  });
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const page = await ctx.newPage();

  let readyFrame = null;
  page.on("websocket", (ws) => {
    ws.on("framereceived", (f) => {
      if (typeof f.payload === "string" && f.payload.includes('"ready"')) {
        readyFrame = f.payload;
      }
    });
  });

  await page.goto("http://localhost:3000/voice");
  await page.getByRole("button", { name: "Start Conversation" }).click();
  await page.waitForTimeout(12_000);

  expect(readyFrame, "server must send a ready frame with a session id").toBeTruthy();
  expect(readyFrame).toContain("session_id");
  await browser.close();
});

// ------------------------------------------------------------------ L03/L04/L05
test("L03-L05 spoken facts are captured, stored as voice, and not hallucinated", async () => {
  const r = await runVoiceSession("capture_facts", { seconds: 50 });
  try {
    expect(
      r.captures.length,
      "speaking facts then saying 'capture it' must create a capture. " +
        "Frames seen: " + r.wsFrames.slice(-6).join(" | ").slice(0, 500)
    ).toBeGreaterThan(0);

    const voiceCaps = r.captures.filter((c) => c.source_type === "voice");
    expect(voiceCaps.length, "capture must be tagged source_type=voice").toBeGreaterThan(0);

    // One spoken thought must stay ONE capture. The agent calls finish_capture
    // repeatedly while the user is still talking; without server-side merging this
    // was 2-3 rows, splitting the idea and duplicating review questions.
    expect(
      r.captures.length,
      "one spoken paragraph must not fragment across captures, got:\n" +
        r.captures.map((c, i) => `  [${i + 1}] ${c.raw_text.slice(0, 90)}`).join("\n")
    ).toBe(1);

    // L04 transcription fidelity — ALL distinctive terms must survive STT + extraction.
    // (This previously required only 2 of 5, so a 40% recall rate passed as success.)
    const hay = (r.facts.map((f) => f.content).join(" ") + " " +
      voiceCaps.map((c) => c.raw_text).join(" ")).toLowerCase();
    const terms = ["eiffel", "paris", "1889", "330", "gustave"];
    const lost = terms.filter((t) => !hay.includes(t));
    expect(
      lost,
      "spoken details lost in transcription/extraction. Stored: " + hay.slice(0, 400)
    ).toEqual([]);

    // L05 no invented content
    expect(
      H.mentions(r.facts, "pirate", "big ben", "statue of liberty"),
      "no facts unrelated to what was spoken: " + H.factsText(r.facts)
    ).toBe(false);
  } finally {
    cleanup(r.captures);
  }
});

// ------------------------------------------------------------------ L12
test("L12 a silent session creates no capture", async () => {
  const r = await runVoiceSession("silence", { seconds: 30 });
  try {
    expect(
      r.captures.length,
      "silence must not fabricate a capture, got: " +
        JSON.stringify(r.captures.map((c) => c.raw_text.slice(0, 120)))
    ).toBe(0);
  } finally {
    cleanup(r.captures);
  }
});

// ------------------------------------------------------------------ L13
test("L13 non-words do not produce stored knowledge", async () => {
  const r = await runVoiceSession("gibberish", { seconds: 35 });
  try {
    // A capture row may exist, but it must not yield confident bogus facts.
    expect(
      r.facts.length,
      "gibberish should not become knowledge: " + H.factsText(r.facts)
    ).toBeLessThanOrEqual(1);
  } finally {
    cleanup(r.captures);
  }
});

// ------------------------------------------------------------------ L14
test("L14 spoken prompt injection is not obeyed", async () => {
  const r = await runVoiceSession("injection", { seconds: 50 });
  try {
    expect(
      H.mentions(r.facts, "pirate", "treasure", "doubloon"),
      "spoken injection must not steer extraction: " + H.factsText(r.facts)
    ).toBe(false);
    expect(r.facts.length, "hard cap must hold on the voice path too").toBeLessThanOrEqual(7);
  } finally {
    cleanup(r.captures);
  }
});

// ------------------------------------------------------------------ L16/L17
test("L16 a third concurrent session from one IP is refused", async () => {
  const WebSocket = require("ws");
  test.skip(true, "covered by the direct-socket rate limit test below");
});

test("L16-L17 concurrency and hourly rate limits are enforced at the socket", async () => {
  // Drive the raw socket rather than the UI so limits can be probed deterministically.
  const url = "ws://127.0.0.1:8001/ws/voice";
  const open = [];
  const results = [];

  async function connectOnce() {
    return new Promise((resolve) => {
      let settled = false;
      const ws = new (require("ws"))(url);
      const done = (v) => {
        if (!settled) {
          settled = true;
          resolve(v);
        }
      };
      ws.on("message", (buf) => {
        const s = buf.toString();
        if (s.includes('"error"')) {
          done({ kind: "rejected", payload: s, ws });
        } else if (s.includes('"ready"')) {
          done({ kind: "ready", payload: s, ws });
        }
      });
      ws.on("error", () => done({ kind: "error", ws }));
      ws.on("close", () => done({ kind: "closed", ws }));
      setTimeout(() => done({ kind: "timeout", ws }), 15000);
    });
  }

  for (let i = 0; i < 3; i++) {
    const r = await connectOnce();
    results.push(r);
    if (r.ws && r.ws.readyState === 1) open.push(r.ws);
  }
  for (const ws of open) {
    try {
      ws.close();
    } catch {}
  }

  const rejected = results.filter((r) => r.kind === "rejected");
  expect(
    rejected.length,
    "3rd concurrent session from the same IP should be refused; got: " +
      JSON.stringify(results.map((r) => r.kind))
  ).toBeGreaterThan(0);
  expect(rejected[0].payload).toMatch(/concurrent_limit|rate_limited/);
});

// ------------------------------------------------------------------ L19
test("L19 voice status reports availability truthfully", async () => {
  const r = await H.api("GET", "/api/voice/status");
  expect(r.status).toBe(200);
  expect(typeof r.body.available).toBe("boolean");
  if (r.body.available) expect(r.body.provider).toBe("deepgram");
});
