import { expect, test } from "@playwright/test";

/* T082 — prototype-flow fidelity across the five screens (quickstart B–F, H), incl. the
   theme toggle (light/dark token swap). */

test.describe("UI fidelity", () => {
  test("all five screens are reachable from the sidebar", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Fleet overview" })).toBeVisible();
    await page.getByText("Scorecard", { exact: true }).click();
    await expect(page.getByRole("heading", { name: "Hygiene scorecard" })).toBeVisible();
    await page.getByText("Catalog & policy", { exact: true }).click();
    await expect(page.getByRole("heading", { name: "Check catalog & policy" })).toBeVisible();
    await page.getByText("Providers", { exact: true }).click();
    await expect(page.getByRole("heading", { name: "Providers & access" })).toBeVisible();
  });

  test("theme toggle swaps light/dark tokens", async ({ page }) => {
    await page.goto("/");
    const html = page.locator("html");
    await expect(html).toHaveAttribute("data-theme", "light");
    await page.getByText("Dark", { exact: false }).first().click();
    await expect(html).toHaveAttribute("data-theme", "dark");
  });

  test("access banner and sidebar footer show the active access posture", async ({ page }) => {
    // The posture comes from the server (GET /api/v1/access), so the assertion follows the
    // mode the backend under test runs in instead of hard-coding one. The old "Behind Traefik"
    // caption and HANGAR_FORWARD_AUTH= selector no longer exist (spec 003 / spec 014).
    const posture = await (await page.request.get("/api/v1/access")).json();
    const mode: string = posture.mode;
    await page.goto("/providers");
    await expect(page.getByLabel("Access mode")).toContainText(`HANGAR_ACCESS_MODE=${mode}`);
    await expect(page.getByText(`Access: ${mode}`, { exact: true })).toBeVisible();
    const footer = page.getByTestId("access-footer");
    if (mode === "disabled") {
      await expect(footer).toContainText("no access control");
      await expect(footer).toContainText("evaluation only");
    } else if (mode === "forward-auth") {
      await expect(footer).toContainText("fail-closed");
      await expect(footer).toContainText("behind the reverse proxy");
    } else {
      await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    }
  });
});
