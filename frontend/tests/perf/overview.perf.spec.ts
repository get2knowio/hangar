/* Spec 006 SC-008: with ~500 cached repos across several connections, a cold browser reaches a
   USABLE overview in under five seconds, and no provider is called to render it.

   "Usable" = the stat tiles are rendered, the repo count reads "500 repos" and the first repo
   row is visible. Each run uses a fresh browser context (cold cache: no HTTP cache, no
   TanStack cache, no service worker). Three runs; every one must be under the budget. The
   timings are printed and attached to the report, with the host they ran on. */

import { expect, test } from "@playwright/test";

const BUDGET_MS = 5000;
const RUNS = 3;

test("cold browser reaches a usable overview within budget", async ({ browser }, testInfo) => {
  // Host and fleet size come from playwright.perf.config.ts (which reads the environment).
  const meta = testInfo.config.metadata as { host: string; expectedRepos: number };
  const EXPECTED_REPOS = meta.expectedRepos;
  const timings: number[] = [];
  for (let run = 0; run < RUNS; run++) {
    const context = await browser.newContext();
    const page = await context.newPage();
    const apiCalls: string[] = [];
    page.on("request", (req) => {
      const url = new URL(req.url());
      if (url.pathname.startsWith("/api/")) apiCalls.push(`${req.method()} ${url.pathname}`);
    });

    const start = Date.now();
    await page.goto("/", { waitUntil: "commit" });
    await expect(page.getByText("Open PRs").first()).toBeVisible({ timeout: BUDGET_MS * 2 });
    await expect(page.getByText(`${EXPECTED_REPOS} repos`).first()).toBeVisible({ timeout: BUDGET_MS * 2 });
    await expect(page.getByText(/^repo-\d{4}$/).first()).toBeVisible({ timeout: BUDGET_MS * 2 });
    const elapsed = Date.now() - start;
    timings.push(elapsed);

    // Rendering the overview never asks the server to sync (that would reach a provider).
    expect(apiCalls.filter((c) => c.startsWith("POST"))).toEqual([]);
    await context.close();
  }

  const host = `${meta.host} · ${browser.browserType().name()} ${browser.version()}`;
  const line = `overview usable in ${timings.join(" / ")} ms (budget ${BUDGET_MS} ms, ${EXPECTED_REPOS} repos) on ${host}`;
  console.log(line);
  await testInfo.attach("overview-timings", { body: JSON.stringify({ timings, budget_ms: BUDGET_MS, host }, null, 2), contentType: "application/json" });
  for (const t of timings) expect(t).toBeLessThan(BUDGET_MS);
});
