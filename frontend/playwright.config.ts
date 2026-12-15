import { defineConfig } from "@playwright/test";

/* Two modes.

   Default: drive the prototype flows against the dev server (quickstart scenarios B–F, H).
   The backend must be running on :8000 (seeded) and the SPA on :5173.

   Packaged (spec 005): when HANGAR_SMOKE_BASE_URL is set, run only tests/packaged against an
   already-running container (started by scripts/release/smoke_image.sh). No dev server is
   started, so what loads is the production SPA baked into the image. */
const packagedBaseUrl = process.env.HANGAR_SMOKE_BASE_URL;

export default packagedBaseUrl
  ? defineConfig({
      testDir: "./tests/packaged",
      timeout: 30_000,
      retries: 0,
      workers: 1,
      metadata: { expectedVersion: process.env.HANGAR_SMOKE_EXPECT_VERSION ?? "" },
      use: { baseURL: packagedBaseUrl, trace: "retain-on-failure" },
    })
  : defineConfig({
      testDir: "./tests/e2e",
      timeout: 30_000,
      use: { baseURL: "http://127.0.0.1:5173", trace: "on-first-retry" },
      webServer: {
        command: "npm run dev",
        url: "http://127.0.0.1:5173",
        reuseExistingServer: true,
        timeout: 60_000,
      },
    });
