import { defineConfig, devices } from "@playwright/test";

/* The packaged first-run journey (spec 014, contracts/journey.md). Run by
   scripts/quickstart/run_journey.py between the guide's own command blocks, against the
   containers the guide started — never a dev server. One phase per invocation:

     HANGAR_JOURNEY_PHASE=demo     the isolated demo (HANGAR_JOURNEY_DEMO_URL, default :8001)
     HANGAR_JOURNEY_PHASE=live     the real instance, fresh (HANGAR_JOURNEY_LIVE_URL, default :8000)
     HANGAR_JOURNEY_PHASE=restart  the real instance after `docker compose restart`

   A missing or unknown phase is an error, never "run everything". */
const phase = process.env.HANGAR_JOURNEY_PHASE ?? "";
const urls: Record<string, string> = {
  demo: process.env.HANGAR_JOURNEY_DEMO_URL ?? "http://127.0.0.1:8001",
  live: process.env.HANGAR_JOURNEY_LIVE_URL ?? "http://127.0.0.1:8000",
  restart: process.env.HANGAR_JOURNEY_LIVE_URL ?? "http://127.0.0.1:8000",
};
if (!(phase in urls)) {
  throw new Error(`HANGAR_JOURNEY_PHASE must be one of ${Object.keys(urls).join(", ")} (got "${phase}")`);
}

export default defineConfig({
  testDir: "./tests/journey",
  testMatch: `${phase}.spec.ts`,
  outputDir: process.env.HANGAR_JOURNEY_OUTPUT ?? "test-results/journey",
  timeout: 45_000,
  retries: 0,
  workers: 1,
  reporter: [["list"]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL: urls[phase],
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
});
