import { expect, test } from "@playwright/test";
import { JOURNEY_CONNECTION, SCREENS, expectNoHorizontalOverflow, firstRun, guideStep, watchFailures } from "./helpers";

/* Phase `live`: the real instance right after the guide's `.env`, `up` and `health` blocks
   (spec 014 US1, US3, US4). Serial: the provider-error test adds the connection that the
   `restart` phase looks for. */

test.describe.configure({ mode: "serial" });

test("a fresh instance shows the empty state and the five steps", async ({ page, request }) => {
  const failures = watchFailures(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "No repositories yet" })).toBeVisible();
  await expect(page.getByRole("note", { name: "Demo data" })).toHaveCount(0);
  const steps = page.getByTestId("first-run").locator("li[data-step]");
  await expect(steps).toHaveCount(5);
  // The guide's `.env` set access `disabled` and generated a key.
  await expect(guideStep(page, "protect_access")).toContainText("1. Protect access — To do");
  await expect(guideStep(page, "encryption_key")).toContainText("2. Encryption key — Done");
  await expect(guideStep(page, "connect")).toContainText("3. Connect read-only — To do");
  await expect(guideStep(page, "first_sync")).toContainText("4. First sync — To do");
  await expect(guideStep(page, "review_finding")).toContainText("5. Review a failing check — To do");
  await expect(guideStep(page, "protect_access").getByRole("link", { name: /How to protect access/ })).toHaveAttribute(
    "href",
    /\/docs\/quickstart\.md#protect-access$/,
  );
  // The sidebar states the real access posture, not a guessed one.
  await expect(page.getByTestId("access-footer")).toContainText("no access control");
  const fr = await firstRun(request);
  expect(fr.demo.fixture_connections).toBe(0);
  expect(failures).toEqual([]);
});

test("the keyboard reaches everything, with a visible focus ring", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "No repositories yet" })).toBeVisible();
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to main content" });
  await expect(skip).toBeFocused();
  const outline = await skip.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outline).not.toBe("none");
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();

  // Tab forward to the Scorecard link in the sidebar and follow it with Enter.
  const scorecard = page.getByRole("navigation", { name: "Fleet" }).getByRole("link", { name: /Scorecard/ });
  await page.goto("/");
  for (let i = 0; i < 25 && !(await scorecard.evaluate((el) => el === document.activeElement)); i++) {
    await page.keyboard.press("Tab");
  }
  await expect(scorecard).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/scorecard$/);
  await expect(scorecard).toHaveAttribute("aria-current", "page");
  await expect(page).toHaveTitle("Hygiene scorecard · Hangar");
  // Focus moves to the new screen so a screen reader announces it.
  await expect(page.locator("#main")).toBeFocused();
});

test("zero results say so", async ({ page }) => {
  await page.goto("/scorecard");
  await expect(page.getByTestId("scorecard-empty")).toContainText("No repositories in this scope yet");
});

test("narrow screens never scroll sideways", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  for (const path of SCREENS) {
    await page.goto(path);
    await expect(page.locator("#main")).toBeVisible();
    await page.waitForLoadState("networkidle");
    await expectNoHorizontalOverflow(page);
  }
});

test("loading and a failed load are announced, and Try again recovers", async ({ page }) => {
  let release: () => void = () => undefined;
  const held = new Promise<void>((r) => (release = r));
  await page.route("**/api/v1/first-run", async (route) => {
    await held;
    await route.continue();
  });
  await page.goto("/");
  await expect(page.getByRole("status").filter({ hasText: "Loading first-run steps…" })).toBeVisible();
  release();
  await expect(guideStep(page, "connect")).toBeVisible();
  await page.unroute("**/api/v1/first-run");

  await page.route("**/api/v1/fleet/overview**", (route) => route.fulfill({ status: 502, body: "bad gateway" }));
  await page.goto("/");
  // The client retries a failed read three times with backoff before it gives up.
  const alert = page.getByRole("alert").filter({ hasText: /server returned an error/ });
  await expect(alert).toBeVisible({ timeout: 20_000 });
  await page.unroute("**/api/v1/fleet/overview**");
  await alert.getByRole("button", { name: /Try again/ }).click();
  await expect(page.getByRole("heading", { name: "No repositories yet" })).toBeVisible();
});

test("a provider error shows in the guide, and Retry sync queues another attempt", async ({ page, request }) => {
  // The connection screen belongs to spec 013; the journey adds the connection through the API.
  // Port 9 on the container's loopback refuses, so the sync fails with a provider error.
  const add = await request.post("/api/v1/providers", {
    data: {
      provider_type: "github",
      label: JOURNEY_CONNECTION,
      scope: "org",
      credential: "ghp_journey_not_a_real_token",
      base_url: "https://127.0.0.1:9",
      writable: false,
    },
  });
  expect(add.status(), await add.text()).toBe(201);

  await page.goto("/");
  await expect(guideStep(page, "connect")).toContainText("3. Connect read-only — Done");
  const sync = guideStep(page, "first_sync");
  await expect(sync).toContainText(/4\. First sync — (Waiting|Needs attention)/);
  // Adding a connection does not sync it; unless the scheduled poll got there first, start it.
  if ((await sync.getAttribute("data-state")) === "waiting") {
    await expect(sync).toContainText("The scheduled poll runs it");
    await sync.getByRole("button", { name: /Sync now/ }).click();
    await expect(page.getByRole("status").filter({ hasText: /Sync/ }).first()).toBeVisible();
  }

  // The page polls while a step is waiting; the failure lands without a reload.
  await expect(sync).toContainText("4. First sync — Needs attention", { timeout: 30_000 });
  await expect(sync).toContainText(JOURNEY_CONNECTION);
  const retry = sync.getByRole("button", { name: /Retry sync/ });
  await expect(retry).toBeVisible();
  const accepted = page.waitForResponse((r) => /\/api\/v1\/providers\/[^/]+\/sync$/.test(r.url()));
  await retry.click();
  expect((await accepted).status()).toBe(202);
});

test("deep links load directly and survive a reload", async ({ page }) => {
  const failures = watchFailures(page);
  await page.goto("/catalog#check-license");
  await expect(page.locator("#check-license")).toBeVisible();
  await page.reload();
  await expect(page.locator("#check-license")).toBeVisible();
  await page.goto("/providers");
  await expect(page.getByRole("heading", { name: "Providers & access" })).toBeVisible();
  await expect(page.getByText(JOURNEY_CONNECTION).first()).toBeVisible();
  expect(failures).toEqual([]);
});
