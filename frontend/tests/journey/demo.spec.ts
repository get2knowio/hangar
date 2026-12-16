import { expect, test } from "@playwright/test";
import { SCREENS, expectNoHorizontalOverflow, firstRun, guideStep, watchFailures } from "./helpers";

/* Phase `demo`: the isolated demo started by `docker compose -f demo.compose.yaml up -d --wait`
   (spec 014 US2). Every screen says it is a demo, the guide reaches a simulated finding in one
   click, every fix on a fixture is labelled simulated, and deep links survive a reload. */

test("every screen says it is a demo of simulated data", async ({ page }) => {
  const failures = watchFailures(page);
  for (const path of [...SCREENS, "/repos/gh-main/hangar"]) {
    await page.goto(path);
    const banner = page.getByRole("note", { name: "Demo data" });
    await expect(banner, path).toContainText("Demo — simulated data.");
    await expect(banner).toContainText("nothing is read from or written to a provider");
    await expect(banner.getByRole("link", { name: /Leave the demo/ })).toHaveAttribute(
      "href",
      /\/docs\/quickstart\.md#leave-the-demo$/,
    );
  }
  expect(failures).toEqual([]);
});

test("the guide reaches a simulated finding in one click", async ({ page, request }) => {
  const fr = await firstRun(request);
  expect(fr.demo.fixture_connections).toBeGreaterThan(0);
  expect(fr.demo.live_connections).toBe(0);
  expect(fr.target?.simulated).toBe(true);
  const target = fr.target!;

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Fleet overview" })).toBeVisible();
  const guide = page.getByTestId("first-run");
  // Open by default on the demo, and says what the finding is.
  await expect(guide).toHaveAttribute("open", "");
  await expect(guide).toContainText("This is the demo");
  await expect(guide).toContainText("simulated fixture");
  const review = guideStep(page, "review_finding");
  await expect(review).toContainText("Review a failing check — Done");
  await expect(review).toContainText("Demo: ");

  await review.getByRole("link").click();
  // The target's href is an in-app path with the check's anchor (`…#check-<id>`).
  expect(target.href.endsWith(`#check-${target.check_id}`)).toBe(true);
  await expect(page).toHaveURL(new URL(target.href, page.url()).href);
  await expect(page.locator(`#check-${target.check_id}`)).toBeVisible();
});

test("a fix on a fixture is labelled simulated and writes nothing until confirmed", async ({ page }) => {
  // `hangar` on gh-main is writable in the fixtures and fails LICENSE (a PR-tier check).
  await page.goto("/repos/gh-main/hangar");
  await page.getByRole("button", { name: "Open fix PR" }).first().click();
  const dialog = page.getByRole("dialog", { name: /^Preview: / });
  await expect(dialog).toContainText("Simulated — demo connection; nothing real is read or written.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByTestId("check-row-license")).toBeVisible();
});

test("a deep link to a finding survives a reload", async ({ page }) => {
  await page.goto("/repos/gh-main/hangar#check-license");
  const row = page.getByTestId("check-row-license");
  await expect(row).toBeFocused();
  await page.reload();
  await expect(row).toBeFocused();
  await expect(page).toHaveTitle("Repository · Hangar");
  // Opened from a link with no history in the app, Back stays in the app.
  await page.getByRole("button", { name: /Back/ }).click();
  await expect(page).toHaveURL(new URL("/", page.url()).href);
  await expect(page.getByRole("heading", { name: "Fleet overview" })).toBeVisible();
});

test("populated screens fit a narrow viewport; wide tables scroll in their own region", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  for (const path of [...SCREENS, "/repos/gh-main/hangar"]) {
    await page.goto(path);
    await expect(page.locator("#main")).toBeVisible();
    await page.waitForLoadState("networkidle");
    await expectNoHorizontalOverflow(page);
  }
  await page.goto("/scorecard");
  const matrix = page.getByRole("region", { name: "Scorecard matrix" });
  await expect(matrix).toBeVisible();
  // The region is focusable, so a keyboard user can scroll it.
  await matrix.focus();
  await expect(matrix).toBeFocused();
});

test("the fleet table is operable by keyboard", async ({ page }) => {
  await page.goto("/");
  const sort = page.getByRole("button", { name: /^Hygiene, not sorted/ });
  await sort.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: /^Hygiene, (ascending|descending)/ })).toBeVisible();
  const first = page.getByRole("region", { name: "Repositories" }).getByRole("link").first();
  await first.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/repos\/[^/]+\/[^/]+$/);
  await expect(page).toHaveTitle("Repository · Hangar");
});
