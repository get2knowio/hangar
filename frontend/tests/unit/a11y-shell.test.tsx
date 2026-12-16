/* Keyboard, screen-reader and honest-state behaviour of the shell and the fleet tables
   (spec 014 FR-011/FR-012). Real keyboard traversal and a narrow viewport are exercised on the
   packaged image by the Playwright journey; these pin the semantics each component owns. */

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

const me = vi.hoisted(() => ({ current: undefined as unknown }));
vi.mock("../../src/lib/api", () => ({
  useMe: () => ({ data: me.current }),
  useOverview: () => ({ data: { summary: { ci_failing: 2, critical_alerts: 1 } } }),
  useScorecard: () => ({ data: { rows: [] } }),
  logout: vi.fn(),
}));
vi.mock("../../src/app/state", () => ({ useConnection: () => ({ active: "all" }) }));

import { Sidebar } from "../../src/app/Sidebar";
import { ErrorState } from "../../src/components/ErrorState";
import { RepoTable } from "../../src/components/RepoTable";
import { ScorecardMatrix } from "../../src/components/ScorecardMatrix";
import type { Overview, Scorecard } from "../../src/lib/api";

afterEach(() => {
  me.current = undefined;
  vi.restoreAllMocks();
});

function renderSidebar(path = "/scorecard") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Sidebar />
    </MemoryRouter>,
  );
}

describe("Sidebar", () => {
  it("is a navigation landmark of real links, with the current screen announced", () => {
    me.current = { access_mode: "disabled", user_header: "Remote-User" };
    renderSidebar("/scorecard");
    const nav = screen.getByRole("navigation", { name: "Fleet" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/", "/scorecard", "/catalog", "/providers"]);
    expect(within(nav).getByRole("link", { name: /Scorecard/ })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: /Overview/ })).not.toHaveAttribute("aria-current");
    // The urgency badge is read out with what it counts, not as a bare number.
    expect(within(nav).getByRole("link", { name: /Overview/ })).toHaveTextContent("3 need attention");
  });

  it("says there is no access control in disabled mode (regression: claimed fail-closed behind Traefik)", () => {
    me.current = { access_mode: "disabled", user_header: "Remote-User" };
    renderSidebar();
    const footer = screen.getByTestId("access-footer");
    expect(footer).toHaveTextContent("no access control");
    expect(footer).not.toHaveTextContent(/fail-closed|Traefik/);
  });

  it("claims nothing about access before /me answers", () => {
    renderSidebar();
    expect(screen.queryByTestId("access-footer")).toBeNull();
    expect(screen.queryByText(/Access:/)).toBeNull();
  });

  it("names the proxy header in forward-auth mode", () => {
    me.current = { access_mode: "forward-auth", user_header: "X-authentik-username" };
    renderSidebar();
    expect(screen.getByTestId("access-footer")).toHaveTextContent("X-authentik-username · fail-closed");
  });
});

type Row = NonNullable<Overview["repos"]>[number];
const row = (id: string, connection_id: string, ci: string): Row =>
  ({ id, connection_id, connection_badge: connection_id, description: "", ci, open_prs: 0, bot_prs: 0, hygiene_pct: 50 }) as Row;

describe("RepoTable", () => {
  it("sorts by keyboard-operable buttons that announce their state", () => {
    render(
      <MemoryRouter>
        <RepoTable repos={[row("b", "c1", "pass"), row("a", "c1", "fail")]} />
      </MemoryRouter>,
    );
    const sort = screen.getByRole("button", { name: /^Repository, not sorted/ });
    fireEvent.click(sort);
    expect(screen.getByRole("button", { name: /^Repository, ascending/ })).toBeInTheDocument();
    const links = screen.getAllByRole("link");
    expect(links.map((l) => l.textContent)).toEqual(["a", "b"]);
  });

  it("makes every repo a link and names its CI state in text", () => {
    render(
      <MemoryRouter>
        <RepoTable repos={[row("api", "gh-a", "fail"), row("api", "gh-b", "pass")]} />
      </MemoryRouter>,
    );
    const links = screen.getAllByRole("link", { name: "api" });
    // Same-named repos on two connections stay two distinct destinations.
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/repos/gh-a/api", "/repos/gh-b/api"]);
    expect(screen.getByText("CI: failing")).toBeInTheDocument();
    expect(screen.getByText("CI: passing")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Repositories" })).toHaveAttribute("tabindex", "0");
  });
});

describe("ScorecardMatrix", () => {
  const data = {
    repo_count: 2,
    groups: [{ label: "Project meta", span: 1 }],
    checks: [{ id: "license", label: "LICENSE present", fail_count: 1 }],
    rows: [
      { repo_id: "api", connection_id: "gh-a", connection_badge: "gh-a", hygiene_pct: 0, cells: ["fail"] },
      { repo_id: "api", connection_id: "gh-b", connection_badge: "gh-b", hygiene_pct: 100, cells: ["pass"] },
    ],
  } as unknown as Scorecard;

  it("keys rows by connection: same-named repos render as two rows with their own links", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    render(
      <MemoryRouter>
        <ScorecardMatrix data={data} failingOnly={false} />
      </MemoryRouter>,
    );
    const links = screen.getAllByRole("link");
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/repos/gh-a/api", "/repos/gh-b/api"]);
    // Regression: rows were keyed by repo id alone (duplicate React keys across connections).
    expect(errors.mock.calls.flat().join(" ")).not.toMatch(/same key/);
  });

  it("names every status cell and makes an actionable fail count a button", () => {
    render(
      <MemoryRouter>
        <ScorecardMatrix data={data} failingOnly={false} />
      </MemoryRouter>,
    );
    expect(screen.getByText("LICENSE present: Failing")).toBeInTheDocument();
    expect(screen.getByText("LICENSE present: Pass")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Plan a bulk fix for LICENSE present: 1 failing" })).toBeInTheDocument();
  });
});

describe("ErrorState", () => {
  it("is announced and its retry is a button", () => {
    const retry = vi.fn();
    render(<ErrorState title="Couldn't load the fleet" error={{ status: 502 }} onRetry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't load the fleet");
    fireEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(retry).toHaveBeenCalled();
  });
});
