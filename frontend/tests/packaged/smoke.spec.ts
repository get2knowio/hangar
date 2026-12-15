import { expect, test, type Page } from "@playwright/test";

/* Packaged smoke (spec 005, FR-008): the production SPA served by the image loads in a real
   browser against an empty, non-demo database. Run by scripts/release/smoke_image.sh with
   HANGAR_SMOKE_BASE_URL (and HANGAR_SMOKE_EXPECT_VERSION when the version is known); the
   config passes the expected version through `metadata`. */

/** Record every same-origin request that failed or returned an error status. */
function watchFailures(page: Page, baseURL: string): string[] {
  const failures: string[] = [];
  const origin = new URL(baseURL).origin;
  page.on("requestfailed", (req) => {
    if (req.url().startsWith(origin)) failures.push(`${req.method()} ${req.url()} failed`);
  });
  page.on("response", (res) => {
    if (res.url().startsWith(origin) && res.status() >= 400) {
      failures.push(`${res.request().method()} ${res.url()} -> ${res.status()}`);
    }
  });
  return failures;
}

test("the app shell and fleet overview load", async ({ page, baseURL }, testInfo) => {
  const expectedVersion = String(testInfo.config.metadata.expectedVersion ?? "");
  const failures = watchFailures(page, baseURL ?? "");
  await page.goto("/");
  // An empty fleet renders the empty state; a populated one the overview. Either proves the
  // SPA booted and reached the API.
  await expect(
    page.getByRole("heading", { name: /^(Fleet overview|No repositories yet)$/ }),
  ).toBeVisible();
  if (expectedVersion) {
    await expect(page.getByText(`Hangar v${expectedVersion}`, { exact: true })).toBeVisible();
  }
  await page.waitForLoadState("networkidle");
  expect(failures).toEqual([]);
});

test("the check catalog loads from the API", async ({ page, baseURL }) => {
  const failures = watchFailures(page, baseURL ?? "");
  await page.goto("/catalog");
  await expect(page.getByRole("heading", { name: "Check catalog & policy" })).toBeVisible();
  await expect(page.getByText(/\d+ of \d+ checks active/)).toBeVisible();
  await page.waitForLoadState("networkidle");
  expect(failures).toEqual([]);
});

test("a client-side route deep link is served by the SPA fallback", async ({ page }) => {
  const res = await page.goto("/scorecard");
  expect(res?.status()).toBe(200);
  expect(res?.headers()["content-type"] ?? "").toContain("text/html");
});
