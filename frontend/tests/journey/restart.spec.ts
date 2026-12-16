import { expect, test } from "@playwright/test";
import { JOURNEY_CONNECTION, guideStep, watchFailures } from "./helpers";

/* Phase `restart`: the real instance after `docker compose restart` (spec 014 US1). What the
   `live` phase recorded is still there, read from the named volume. */

test("the connection and its failed attempt survive the restart", async ({ page }) => {
  const failures = watchFailures(page);
  await page.goto("/");
  await expect(guideStep(page, "connect")).toContainText("3. Connect read-only — Done");
  await expect(guideStep(page, "first_sync")).toContainText("4. First sync — Needs attention");
  await expect(guideStep(page, "first_sync")).toContainText(JOURNEY_CONNECTION);
  await page.goto("/providers");
  await expect(page.getByText(JOURNEY_CONNECTION).first()).toBeVisible();
  expect(failures).toEqual([]);
});

test("deep links load after the restart", async ({ page }) => {
  await page.goto("/scorecard");
  await expect(page).toHaveTitle("Hygiene scorecard · Hangar");
  await page.reload();
  await expect(page.getByTestId("scorecard-empty")).toBeVisible();
  await page.goto("/catalog#check-license");
  await expect(page.locator("#check-license")).toBeVisible();
});
