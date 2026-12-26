/* Spec 006: staleness is visible and a refresh never claims a success it did not have.
   - summarizeRefresh/refreshMessage: success only when every live attempt ended `ok`;
     partial/failed and not-yet-landed attempts are named; demo fixtures are not waited on.
   - Topbar: a "N stale" chip from summary.freshness.degraded_connections.
   - Providers card: last attempt, last success and coverage as three separate facts.
   - RepoTable: a stale / failing marker from repos[].freshness. */

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import {
  ago,
  describeAttempt,
  describeCoverage,
  refreshMessage,
  refreshSettled,
  repoMarker,
  summarizeRefresh,
  type SyncAttempt,
} from "../../src/lib/freshness";

const attempt = (outcome: SyncAttempt["outcome"], reason: SyncAttempt["reason"] = null): SyncAttempt => ({
  trigger: "manual",
  outcome,
  reason,
  listing_complete: outcome !== "failed",
  listed: 10,
  attempted: 10,
  observed: outcome === "ok" ? 10 : 7,
  failed: outcome === "ok" ? 0 : 3,
  deferred: 0,
  pruned: 0,
  renamed: 0,
  requests: 42,
  retry_after_seconds: null,
});

describe("refresh outcome", () => {
  const before = new Map<string, string | null>([
    ["a", "2026-01-01T00:00:00Z"],
    ["b", null],
  ]);

  it("reports success only when every live attempt landed ok", () => {
    const r = summarizeRefresh(before, [
      { id: "a", label: "gh:a", last_attempt_at: "2026-01-02T00:00:00Z", last_attempt: attempt("ok") },
      { id: "b", label: "gh:b", last_attempt_at: "2026-01-02T00:00:00Z", last_attempt: attempt("ok") },
      { id: "d", label: "demo", demo: true },
    ]);
    expect(r).toEqual({ live: 2, ok: 2, notOk: [], pending: [] });
    expect(refreshMessage(r)).toEqual({ text: "Fleet refreshed" });
  });

  it("names partial, failed and not-landed connections in an error toast", () => {
    const cards = [
      { id: "a", label: "gh:a", last_attempt_at: "2026-01-02T00:00:00Z", last_attempt: attempt("partial", "rate_limited") },
      { id: "b", label: "gh:b", last_attempt_at: null, last_attempt: null },
    ];
    expect(refreshSettled(before, cards)).toBe(false);
    const r = summarizeRefresh(before, cards);
    expect(r).toEqual({ live: 2, ok: 0, notOk: ["gh:a"], pending: ["gh:b"] });
    const m = refreshMessage(r);
    expect(m.tone).toBe("error");
    expect(m.text).toContain("0/2 ok");
    expect(m.text).toContain("gh:a");
    expect(m.text).toContain("gh:b");
  });

  it("an unchanged attempt time is not a landed attempt (old outcome is not re-reported)", () => {
    const r = summarizeRefresh(before, [
      { id: "a", label: "gh:a", last_attempt_at: "2026-01-01T00:00:00Z", last_attempt: attempt("ok") },
    ], "a");
    expect(r.pending).toEqual(["gh:a"]);
  });

  it("does not wait on or claim a refresh of demo fixtures", () => {
    const r = summarizeRefresh(new Map(), [{ id: "d", label: "demo", demo: true }]);
    expect(r.live).toBe(0);
    expect(refreshMessage(r).text).toMatch(/demo data only/);
    expect(refreshMessage(r).tone).toBeUndefined();
  });
});

describe("fact formatting", () => {
  it("describes attempts, coverage and ages", () => {
    expect(describeAttempt(null)).toBe("never");
    expect(describeAttempt(attempt("failed", "credential_unavailable"))).toBe("failed · credential unavailable");
    expect(describeCoverage({ repos: 500, fresh: 480, stale: 15, failing: 5, never_observed: 0 })).toBe(
      "480/500 fresh · 15 stale · 5 failing",
    );
    const now = new Date("2026-01-01T01:00:00Z");
    expect(ago(null, now)).toBe("never");
    expect(ago("2026-01-01T00:30:00", now)).toBe("30m ago"); // naive ISO read as UTC
    expect(ago("2026-01-01T00:59:30+00:00", now)).toBe("just now");
  });

  it("marks failing, never-observed and stale repos, and nothing when fresh", () => {
    const base = { last_observed_at: "2026-01-01T00:00:00Z", last_attempt_at: null, sync_error: null, stale: false };
    expect(repoMarker(base)).toBeNull();
    expect(repoMarker({ ...base, stale: true })?.label).toBe("stale");
    expect(repoMarker({ ...base, sync_error: "inaccessible", stale: true })?.label).toBe("failing");
    expect(repoMarker({ ...base, last_observed_at: null, stale: true })?.label).toBe("never observed");
  });
});

// ---------------------------------------------------------------- components
const useOverview = vi.hoisted(() => vi.fn());
const providersData = vi.hoisted(() => ({ current: undefined as unknown }));
vi.mock("../../src/lib/api", () => ({
  useOverview: (c: string) => useOverview(c),
  useSyncFleet: () => ({ mutate: vi.fn(), isPending: false }),
  useProviders: () => ({ data: providersData.current, isLoading: false, isError: false, refetch: vi.fn() }),
  useAudit: () => ({ data: [] }),
  useAccess: () => ({ data: undefined, isError: false }),
  useSyncConnection: () => ({ mutate: vi.fn(), isPending: false, variables: undefined }),
  useAddConnection: () => ({ mutate: vi.fn(), isPending: false }),
  useConnectionRepos: () => ({ data: null, isLoading: false, isError: false }),
  useSetConnectionRepos: () => ({ mutate: vi.fn(), isPending: false }),
  useRemoveConnection: () => ({ mutate: vi.fn(), isPending: false }),
  useReplaceCredential: () => ({ mutate: vi.fn(), isPending: false }),
  useAgentTokens: () => ({ data: undefined, isError: false }),
  useIssueAgentToken: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  useRevokeAgentToken: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
}));
vi.mock("../../src/app/state", () => ({
  useConnection: () => ({ active: "all" }),
  useTheme: () => ({ theme: "dark", toggle: vi.fn() }),
  useToast: () => ({ show: vi.fn() }),
}));
vi.mock("../../src/components/ConnSwitcher", () => ({ ConnSwitcher: () => null }));

import { Topbar } from "../../src/app/Topbar";
import { RepoTable } from "../../src/components/RepoTable";
import { Providers } from "../../src/screens/Providers";

describe("Topbar stale chip", () => {
  it("shows how many connections are degraded", () => {
    useOverview.mockReturnValue({ data: { summary: { synced: "3h ago", freshness: { degraded_connections: 2 } } } });
    render(<MemoryRouter><Topbar /></MemoryRouter>);
    expect(screen.getByText("synced 3h ago")).toBeInTheDocument();
    expect(screen.getByText("2 stale")).toBeInTheDocument();
  });

  it("shows no chip when nothing is degraded", () => {
    useOverview.mockReturnValue({ data: { summary: { synced: "1m ago", freshness: { degraded_connections: 0 } } } });
    render(<MemoryRouter><Topbar /></MemoryRouter>);
    expect(screen.queryByText(/\d+ stale/)).not.toBeInTheDocument();
  });
});

describe("Providers card freshness facts", () => {
  it("shows last attempt, last success and coverage separately", () => {
    providersData.current = {
      access: { mode: "disabled" },
      app_registrations: [],
      connections: [
        {
          id: "gh-acme", label: "gh:acme", type: "GitHub", demo: false, repos: 500,
          synced: "2h ago", last_sync_at: null, last_success_at: null,
          last_attempt_at: new Date().toISOString(),
          last_attempt: attempt("partial", "rate_limited"),
          coverage: { repos: 500, fresh: 480, stale: 15, failing: 5, never_observed: 0 },
          degraded: true,
        },
      ],
    };
    render(<MemoryRouter><Providers /></MemoryRouter>);
    const facts = screen.getByTestId("freshness-facts");
    expect(facts).toHaveTextContent("Last attempt");
    expect(facts).toHaveTextContent("partial · rate limited");
    expect(facts).toHaveTextContent("Last success");
    expect(facts).toHaveTextContent("never");
    expect(facts).toHaveTextContent("480/500 fresh · 15 stale · 5 failing");
    // The card's dot is the connection's health with its label — not a hardcoded green.
    const health = screen.getByTestId("connection-health");
    expect(health).toHaveAttribute("data-tone", "warn");
    expect(health).toHaveTextContent("last sync partial");
    expect(health).toHaveAttribute("title", expect.stringContaining("rate limited"));
  });
});

describe("RepoTable freshness marker", () => {
  it("marks a failing row and leaves a fresh row unmarked", () => {
    const row = (id: string, freshness: object) => ({
      id, connection_id: "gh-acme", connection_badge: "gh", description: "", open_prs: 0, bot_prs: 0,
      ci: "pass", license: null, alerts_total: 0, alerts_tone: "neutral", release_pending_days: null,
      hygiene_pct: 90, freshness,
    });
    render(
      <MemoryRouter>
        <RepoTable
          repos={[
            row("fine", { last_observed_at: "2026-01-01T00:00:00Z", last_attempt_at: null, sync_error: null, stale: false }),
            row("broken", { last_observed_at: "2026-01-01T00:00:00Z", last_attempt_at: null, sync_error: "error", stale: true }),
          ] as never}
        />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("failing")).toHaveLength(1);
    expect(screen.queryByText("stale")).not.toBeInTheDocument();
  });
});
