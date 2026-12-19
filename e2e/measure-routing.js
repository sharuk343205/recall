/**
 * Voice ROUTING measurement — does the agent pick the right function for what the
 * user said? Reports the functions actually invoked, not pass/fail.
 *
 *   node measure-routing.js <fixture> [seconds]
 */
const { chromium } = require("@playwright/test");
const path = require("path");

const EXPECTED = {
  quiz_me: ["start_review_session"],
  capture_facts: ["finish_capture"],
  why_it_matters: ["save_why_it_matters"],
};

async function run(fixture, seconds) {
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

  const agentSaid = [];
  page.on("websocket", (ws) =>
    ws.on("framereceived", (f) => {
      if (typeof f.payload !== "string") return;
      try {
        const d = JSON.parse(f.payload);
        if (d.type === "transcript" || d.type === "agent_text" || d.role === "assistant") {
          if (d.content || d.text) agentSaid.push(String(d.content || d.text));
        }
      } catch {}
    })
  );

  await page.goto("http://localhost:3000/voice");
  await page.getByRole("button", { name: "Start Conversation" }).click();
  await page.waitForTimeout(seconds * 1000);
  const endBtn = page.getByRole("button", { name: "End Session" });
  if (await endBtn.count()) await endBtn.click().catch(() => {});
  await page.waitForTimeout(6000);
  await browser.close();

  console.log("\nFIXTURE: " + fixture);
  console.log("EXPECTED FUNCTION: " + (EXPECTED[fixture] || []).join(", "));
  console.log("AGENT UTTERANCES:");
  agentSaid.slice(0, 8).forEach((t) => console.log("  > " + t.slice(0, 140)));
  console.log(
    "\n(function calls are server-side; check the backend log for " +
      "'Function call:' lines in this window)"
  );
}

run(process.argv[2] || "quiz_me", parseInt(process.argv[3] || "40", 10)).catch((e) => {
  console.error(e);
  process.exit(1);
});
