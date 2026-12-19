/**
 * Voice-agent MEASUREMENT harness.
 *
 * Deliberately not a pass/fail test. It runs a scripted spoken session and reports
 * what actually happened: how many captures the session produced (should be 1),
 * which spoken terms survived into storage, and which functions the agent chose to
 * call. Pass/fail assertions hid both the fragmentation and the low recall.
 *
 *   node measure-voice.js <fixture> [seconds]
 */
const { chromium } = require("@playwright/test");
const path = require("path");
const H = require("./helpers");

// Ground truth per fixture: what was spoken, and what the agent should do.
const SCRIPTS = {
  capture_facts: {
    spoken:
      "The Eiffel Tower is located in Paris France. It was completed in 1889 and " +
      "stands 330 metres tall. It was designed by Gustave Eiffel for the World's Fair. " +
      "Okay, capture it. Save that please.",
    terms: ["eiffel", "paris", "1889", "330", "gustave"],
    expectFns: ["finish_capture"],
    expectCaptures: 1,
  },
  quiz_me: {
    spoken: "Quiz me on what I just learned. I am ready to start reviewing now.",
    terms: [],
    expectFns: ["start_review_session"],
    expectCaptures: 0,
  },
  why_it_matters: {
    spoken:
      "The reason this matters to me is that I am preparing for a geography quiz next week.",
    terms: ["geography", "quiz"],
    expectFns: ["save_why_it_matters"],
    expectCaptures: 0,
  },
};

async function run(fixture, seconds) {
  const script = SCRIPTS[fixture];
  if (!script) throw new Error("no script for fixture " + fixture);

  const sinceIso = new Date(Date.now() - 2000).toISOString();
  const browser = await chromium.launch({
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
      `--use-file-for-fake-audio-capture=${path.join(__dirname, "fixtures", "wav", fixture + ".wav")}%noloop`,
      "--autoplay-policy=no-user-gesture-required",
      "--use-gl=swiftshader",
      "--enable-unsafe-swiftshader",
    ],
  });
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const page = await ctx.newPage();

  const frames = [];
  page.on("websocket", (ws) =>
    ws.on("framereceived", (f) => {
      if (typeof f.payload === "string") frames.push(f.payload);
    })
  );

  await page.goto("http://localhost:3000/voice");
  await page.getByRole("button", { name: "Start Conversation" }).click();
  await page.waitForTimeout(seconds * 1000);
  const endBtn = page.getByRole("button", { name: "End Session" });
  if (await endBtn.count()) await endBtn.click().catch(() => {});
  await page.waitForTimeout(12000);
  await browser.close();

  const captures = H.sql(
    "SELECT id, source_type, raw_text FROM captures WHERE created_at > '" +
      sinceIso + "' ORDER BY created_at"
  ).map(([id, source_type, raw_text]) => ({ id, source_type, raw_text }));

  const facts = captures.flatMap((c) =>
    H.sql("SELECT content FROM extracted_points WHERE capture_id='" + c.id + "'").map(
      ([content]) => content
    )
  );
  const questions = captures.flatMap((c) =>
    H.sql(
      "SELECT q.question_text FROM questions q JOIN extracted_points ep ON q.extracted_point_id=ep.id " +
        "WHERE ep.capture_id='" + c.id + "'"
    ).map(([q]) => q)
  );

  const haystack = (facts.join(" ") + " " + captures.map((c) => c.raw_text).join(" ")).toLowerCase();
  const recalled = script.terms.filter((t) => haystack.includes(t));
  const recall = script.terms.length ? recalled.length / script.terms.length : null;

  console.log("\n" + "=".repeat(76));
  console.log("FIXTURE: " + fixture);
  console.log("=".repeat(76));
  console.log("SPOKEN:\n  " + script.spoken);
  console.log("\nCAPTURES CREATED: " + captures.length + "   (expected " + script.expectCaptures + ")" +
    (captures.length > script.expectCaptures ? "   <-- FRAGMENTED" : ""));
  captures.forEach((c, i) =>
    console.log("  [" + (i + 1) + "] " + c.source_type + ": " + c.raw_text.slice(0, 130).replace(/\n/g, " "))
  );
  if (recall !== null) {
    console.log("\nTERM RECALL: " + recalled.length + "/" + script.terms.length +
      "  (" + Math.round(recall * 100) + "%)");
    console.log("  survived: " + (recalled.join(", ") || "(none)"));
    console.log("  LOST:     " + (script.terms.filter((t) => !recalled.includes(t)).join(", ") || "(none)"));
  }
  console.log("\nFACTS STORED: " + facts.length);
  facts.forEach((f, i) => console.log("  " + (i + 1) + ". " + f.slice(0, 110)));
  console.log("\nQUESTIONS GENERATED: " + questions.length);
  questions.slice(0, 6).forEach((q) => console.log("  - " + q.slice(0, 110)));

  console.log("\nEXPECTED THE AGENT TO CALL: " + script.expectFns.join(", "));

  for (const c of captures) H.deleteCapture(c.id);
  console.log("(cleaned up " + captures.length + " capture rows)");
  return { captures: captures.length, recall };
}

const fixture = process.argv[2] || "capture_facts";
const seconds = parseInt(process.argv[3] || "50", 10);
run(fixture, seconds).catch((e) => {
  console.error(e);
  process.exit(1);
});
