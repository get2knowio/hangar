import { expect, test } from "@playwright/test";

/* T049 / spec 009 — Remediation on the seeded demo connection: Open fix PR → preview (diff +
   side effects) → consent → PR open → "Mark merged (simulated)" → simulated fix; toast +
   audit entry. Runs against the seeded `hangar` repo (LICENSE is a failing PR-tier check on
   a writable demo connection). A live connection offers "Check with provider" instead. */

test.describe("Remediation spectrum", () => {
  test("preview, open fix PR, then the simulated merge", async ({ page }) => {
    await page.goto("/repos/gh-main/hangar");
    await expect(page.getByText("Policy checks & remediation")).toBeVisible();

    // LICENSE present row offers "Open fix PR", which previews the change before writing.
    // Scope to the LICENSE row: other failing PR-tier checks (e.g. Dependabot config) on the
    // same repo offer "Open fix PR" too, so the first one on the page is not this check's.
    const licenseRow = page.getByTestId("check-row-license");
    const openPr = licenseRow.getByText("Open fix PR");
    await expect(openPr).toBeVisible();
    await openPr.click();
    await expect(page.getByTestId("preview-diff")).toContainText("MIT License");
    await expect(page.getByText(/Simulated — demo connection/)).toBeVisible();
    await page.getByText("Open this PR").click();

    // PR open state appears, with the simulated merge (demo only)
    await expect(page.getByText(/PR #\d+ open/).first()).toBeVisible({ timeout: 5000 });
    const markMerged = page.getByText("Mark merged (simulated)").first();
    await expect(markMerged).toBeVisible();
    await markMerged.click();

    // toast confirms the simulated merge
    await expect(page.getByText(/Merged \(simulated\) ·/).first()).toBeVisible();
    await expect(licenseRow).toBeVisible();
  });

  test("audit log records the correction on the providers screen", async ({ page }) => {
    await page.goto("/providers");
    await expect(page.getByText("Audit log — every correction")).toBeVisible();
    await expect(page.getByText("LICENSE present").first()).toBeVisible();
  });

  test("read-only connection offers no write actions", async ({ page }) => {
    await page.goto("/repos/gitea/backup-scripts");
    await expect(page.getByText("read-only · deep-link only")).toBeVisible();
    await expect(page.getByText("Open fix PR")).toHaveCount(0);
  });
});
