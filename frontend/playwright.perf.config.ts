import os from "node:os";
import { defineConfig } from "@playwright/test";

/* Overview performance proof (spec 006, SC-008). Runs ONLY tests/perf against an already
   running, already seeded Hangar that serves the production SPA build (see
   scripts/perf/seed_overview_fleet.py and .github/workflows/overview-perf.yml). No dev server
   is started: Vite's dev mode is not what an operator loads.

   HANGAR_PERF_BASE_URL  the server (default http://127.0.0.1:8106)
   HANGAR_PERF_REPOS     the seeded fleet size the page must report (default 500)
   HANGAR_PERF_CHROME    optional path to a Chrome/Chromium binary to use instead of
                         Playwright's downloaded one (for hosts that cannot download it). */
const chrome = process.env.HANGAR_PERF_CHROME;

export default defineConfig({
  testDir: "./tests/perf",
  timeout: 60_000,
  retries: 0,
  workers: 1,
  metadata: {
    expectedRepos: Number(process.env.HANGAR_PERF_REPOS ?? "500"),
    host: `${os.type()} ${os.release()} · ${os.cpus().length} × ${os.cpus()[0]?.model ?? "?"} · ${Math.round(os.totalmem() / 2 ** 30)} GiB RAM`,
  },
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report-perf" }]],
  use: {
    baseURL: process.env.HANGAR_PERF_BASE_URL ?? "http://127.0.0.1:8106",
    launchOptions: chrome ? { executablePath: chrome } : {},
  },
});
