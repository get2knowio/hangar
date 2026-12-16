import { expect, type APIRequestContext, type Page } from "@playwright/test";

/* Shared steps for the packaged first-run journey (spec 014). Everything here talks to the
   running image over HTTP; nothing imports backend code. */

export const SCREENS = ["/", "/scorecard", "/catalog", "/providers"] as const;

/** The connection the `live` phase adds and the `restart` phase expects to find again. */
export const JOURNEY_CONNECTION = "gh:journey-unreachable";

export type FirstRun = {
  demo: { fixture_connections: number; live_connections: number; mixed: boolean };
  steps: { id: string; state: string; detail: string; action: { kind: string; label: string; href: string | null } | null }[];
  target: { connection_id: string; repo_id: string; check_id: string; href: string; action: string; simulated: boolean } | null;
};

export async function firstRun(request: APIRequestContext): Promise<FirstRun> {
  const res = await request.get("/api/v1/first-run");
  expect(res.status()).toBe(200);
  return (await res.json()) as FirstRun;
}

/** Same-origin requests that failed or returned >= 400, except those a test expects. */
export function watchFailures(page: Page, allow: RegExp[] = []): string[] {
  const failures: string[] = [];
  page.on("response", (res) => {
    const url = res.url();
    if (!url.startsWith(new URL(page.url() || "http://x").origin)) return;
    if (res.status() >= 400 && !allow.some((a) => a.test(url))) {
      failures.push(`${res.request().method()} ${url} -> ${res.status()}`);
    }
  });
  return failures;
}

/** No screen scrolls sideways at this viewport — not the document, and not the app's own
    scrolling body or main region, where clipped controls would sit out of sight. Wide tables
    scroll inside their own labelled region instead. */
export async function expectNoHorizontalOverflow(page: Page) {
  const widths = await page.evaluate(() =>
    ["html", ".hg-body", "#main"].map((sel) => {
      const el = document.querySelector(sel);
      return { sel, scroll: el?.scrollWidth ?? 0, client: el?.clientWidth ?? 0 };
    }),
  );
  for (const w of widths) {
    expect(w.scroll, `${page.url()}: ${w.sel} scrolls sideways`).toBeLessThanOrEqual(w.client + 1);
  }
}

/** The guide's step, located by its id, with its state spelled out in text. */
export function guideStep(page: Page, id: string) {
  return page.getByTestId("first-run").locator(`li[data-step="${id}"]`);
}
