const { test, expect } = require("@playwright/test");
const H = require("../helpers");

const ROUTES = [
  "/", "/capture", "/review", "/questions", "/teach", "/voice", "/loci",
  "/gym", "/search", "/graph", "/analytics", "/reflect", "/history", "/settings",
];

// Next.js dev overlays and benign noise we don't want to fail the build on.
const IGNORABLE = [
  /Download the React DevTools/i,
  /Warning: Extra attributes from the server/i,
  /favicon/i,
  /\[Fast Refresh\]/i,
];
const isReal = (msg) => !IGNORABLE.some((re) => re.test(msg));

test("K01-K02 every route loads with no page errors and no failed API calls", async ({ page }) => {
  const problems = [];

  for (const route of ROUTES) {
    const w = H.watchPage(page);
    await page.goto(route, { waitUntil: "domcontentloaded" });
    // Let client-side fetches settle.
    await page.waitForTimeout(4000);

    const pageErrs = w.pageErrors.filter(isReal);
    const consoleErrs = w.consoleErrors.filter(isReal);
    if (pageErrs.length) problems.push(`${route}: pageerror -> ${pageErrs[0]}`);
    if (w.failedRequests.length) problems.push(`${route}: ${w.failedRequests[0]}`);
    if (consoleErrs.length) problems.push(`${route}: console -> ${consoleErrs[0].slice(0, 160)}`);

    // The app shell must actually render something.
    const text = await page.evaluate(() => document.body.innerText.trim());
    if (text.length < 20) problems.push(`${route}: rendered almost no text (${text.length} chars)`);

    page.removeAllListeners("console");
    page.removeAllListeners("pageerror");
    page.removeAllListeners("response");
  }

  expect(problems, "issues found:\n" + problems.join("\n")).toEqual([]);
});

test("K06 no horizontal overflow at mobile width", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const overflowing = [];
  for (const route of ROUTES) {
    await page.goto(route, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(2500);
    const over = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    if (over > 4) overflowing.push(`${route} overflows by ${over}px`);
  }
  expect(overflowing, overflowing.join("; ")).toEqual([]);
});

test("K03 theme choice survives a reload", async ({ page }) => {
  await page.goto("/settings");
  await page.waitForTimeout(2500);
  await page.evaluate(() => localStorage.setItem("theme", "dark"));
  await page.reload();
  await page.waitForTimeout(2000);
  const isDark = await page.evaluate(
    () => document.documentElement.classList.contains("dark") ||
          document.documentElement.getAttribute("data-theme") === "dark"
  );
  expect(isDark, "dark theme must be reapplied after reload").toBe(true);
});

test("K07 browser back and forward navigate correctly", async ({ page }) => {
  await page.goto("/");
  await page.goto("/questions");
  await page.waitForTimeout(1500);
  await page.goBack();
  await page.waitForTimeout(1500);
  expect(new URL(page.url()).pathname).toBe("/");
  await page.goForward();
  await page.waitForTimeout(1500);
  expect(new URL(page.url()).pathname).toBe("/questions");
});

test("K09 capture UI does not double-submit on a rapid double click", async ({ page }) => {
  const before = H.sqlInt("SELECT count(*) FROM captures");
  await page.goto("/capture");
  await page.waitForTimeout(2500);

  const box = page.locator("textarea").first();
  await box.waitFor({ timeout: 15_000 });
  const marker = "Double click guard probe " + Date.now();
  await box.fill(
    marker + ". The Hubble Space Telescope was launched in 1990 and orbits at about 540 kilometres."
  );

  const submit = page
    .getByRole("button", { name: /capture|save|submit/i })
    .first();
  await submit.waitFor({ timeout: 10_000 });
  await submit.click();
  await submit.click({ force: true }).catch(() => {});

  // Capture takes ~10s of LLM work.
  await page.waitForTimeout(30_000);

  const after = H.sqlInt("SELECT count(*) FROM captures");
  const created = H.sql(
    "SELECT id FROM captures WHERE raw_text LIKE '%" + H.esc(marker) + "%'"
  );
  for (const [id] of created) H.deleteCapture(id);

  expect(
    created.length,
    "a double click must not create two captures"
  ).toBeLessThanOrEqual(1);
  expect(after - before).toBeLessThanOrEqual(1);
});

test("K05 backend failure surfaces an error instead of a blank page", async ({ page }) => {
  // Simulate the API being down for this page only.
  await page.route("**/api/**", (route) => route.abort("failed"));
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(5000);
  const text = await page.evaluate(() => document.body.innerText.trim());
  expect(text.length, "app shell must still render when the API is unreachable").toBeGreaterThan(20);
});

test("K10 graph page degrades gracefully without WebGL", async ({ browser }) => {
  // A context with WebGL disabled emulates a browser/GPU that cannot run sigma.js.
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await page.addInitScript(() => {
    const fail = function () { return null; };
    HTMLCanvasElement.prototype.getContext = new Proxy(
      HTMLCanvasElement.prototype.getContext,
      {
        apply(target, thisArg, args) {
          if (String(args[0]).includes("webgl")) return fail();
          return Reflect.apply(target, thisArg, args);
        },
      }
    );
  });
  await page.goto("/graph", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(6000);
  const text = await page.evaluate(() => document.body.innerText.trim());
  await ctx.close();
  expect(
    text.length,
    "without WebGL the page renders an empty body — the whole React tree fails to mount " +
      "instead of showing a fallback"
  ).toBeGreaterThan(20);
});
