/* Catalog versions & preview checks (issue #263). A check added since the policy was last
   reviewed is preview: the catalog names it in a "new checks since your policy" notice with its
   group and tier, shows it with a preview label instead of a plain toggle, and accepting it —
   fleet-wide here, or for one repo from Repo Detail — always opens on the impact preview (a dry
   run) and applies only on the operator's confirm. The score history shows the annotation. */

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

type Plan = { withdraw?: boolean; body: Record<string, unknown> };

const state = vi.hoisted(() => ({
  catalog: null as unknown,
  repo: null as unknown,
  history: [] as unknown[],
  previewCalls: [] as Plan[],
  acceptCalls: [] as Plan[],
  patchCalls: [] as unknown[],
  syncCalls: [] as string[],
  impact: null as unknown,
  toasts: [] as string[],
}));

const IMPACT = {
  scope: "install",
  policy_id: "default",
  checks: [
    { id: "readme_badges", label: "README badge block", group: "Project meta", tier: "report", tier_label: "Report", introduced_in: 2 },
  ],
  repo_count: 3,
  affected_count: 3,
  changed_count: 2,
  awaiting_sync_count: 0,
  repos: [
    {
      connection_id: "gh",
      repo_id: "api",
      added: ["readme_badges"],
      removed: [],
      before: { score_pct: 90, measured: true, numerator: 9, denominator: 10, unmeasured_reason: null },
      after: { score_pct: 82, measured: true, numerator: 9, denominator: 11, unmeasured_reason: null },
      delta: -8,
      score_changes: true,
      no_change_reason: null,
    },
    {
      connection_id: "gh",
      repo_id: "web",
      added: ["readme_badges"],
      removed: [],
      before: { score_pct: 80, measured: true, numerator: 8, denominator: 10, unmeasured_reason: null },
      after: { score_pct: 82, measured: true, numerator: 9, denominator: 11, unmeasured_reason: null },
      delta: 2,
      score_changes: true,
      no_change_reason: null,
    },
    {
      connection_id: "gh",
      repo_id: "docs",
      added: ["readme_badges"],
      removed: [],
      before: { score_pct: 100, measured: true, numerator: 10, denominator: 10, unmeasured_reason: null },
      after: { score_pct: 100, measured: true, numerator: 11, denominator: 11, unmeasured_reason: null },
      delta: 0,
      score_changes: false,
      no_change_reason: "same_figure",
    },
  ],
  fleet_before: { compliance_pct: 90, measured_repo_count: 3 },
  fleet_after: { compliance_pct: 88, measured_repo_count: 3 },
  catalog_version_before: 1,
  catalog_version_after: 2,
};

vi.mock("../../src/lib/api", async () => {
  const React = await import("react");
  return {
  useCatalog: () => ({ data: state.catalog, isLoading: false, isError: false, refetch: vi.fn() }),
  usePolicyPatch: () => ({ mutate: (p: unknown) => state.patchCalls.push(p) }),
  useScoreHistory: () => ({ data: { events: state.history } }),
  useScorecard: () => ({ data: { rows: [] } }),
  useAcceptancePreview: () => {
    // Like the real mutation: data arrives (and re-renders) after mutate.
    const [plan, setPlan] = React.useState<Plan | null>(null);
    return {
      mutate: (p: Plan) => {
        state.previewCalls.push(p);
        setPlan(p);
      },
      data: plan ? { ...((state.impact as typeof IMPACT) ?? IMPACT), scope: (plan.body.scope as string) ?? "repo" } : undefined,
      isPending: false,
      isError: false,
    };
  },
  useAcceptance: () => ({
    mutate: (plan: Plan, opts?: { onSuccess?: () => void }) => {
      state.acceptCalls.push(plan);
      opts?.onSuccess?.();
    },
    isPending: false,
    isError: false,
  }),
  useSyncConnection: () => ({
    mutate: (id: string, opts?: { onSuccess?: (r: unknown) => void }) => {
      state.syncCalls.push(id);
      opts?.onSuccess?.({ live: 1, ok: 1, notOk: [], pending: [] });
    },
    isPending: false,
  }),
  useSyncFleet: () => ({
    mutate: (_: unknown, opts?: { onSuccess?: (r: unknown) => void }) => {
      state.syncCalls.push("*");
      opts?.onSuccess?.({ live: 2, ok: 2, notOk: [], pending: [] });
    },
    isPending: false,
  }),
  useRepoDetail: () => ({ data: state.repo, isLoading: false, isError: false }),
  useRemediate: () => ({ mutate: vi.fn(), isPending: false }),
  useReconcile: () => ({ mutate: vi.fn(), isPending: false }),
  useRemediationPreview: () => ({ mutate: vi.fn(), isPending: false }),
  remediationError: () => undefined,
  };
});
vi.mock("../../src/app/state", () => ({
  useToast: () => ({ show: (t: string) => state.toasts.push(t) }),
  useConnection: () => ({ active: "all" }),
}));

import { Catalog } from "../../src/screens/Catalog";
import { RepoDetail } from "../../src/screens/RepoDetail";

const NEW_CHECK = {
  id: "readme_badges",
  label: "README badge block",
  group: "Project meta",
  tier: "report",
  tier_label: "Report",
  introduced_in: 2,
  repo_accepted_count: 1,
};

function catalog(preview: boolean) {
  return {
    enabled_count: 1,
    total_count: 2,
    catalog_version: 2,
    baseline_catalog_version: 1,
    policy_catalog_version: preview ? 1 : 2,
    preview_count: preview ? 1 : 0,
    new_checks: preview ? [NEW_CHECK] : [],
    groups: [
      {
        group: "Project meta",
        checks: [
          {
            id: "license",
            label: "License present",
            tier_label: "API · PR",
            enabled: true,
            state: "enabled",
            introduced_in: 1,
            has_target: false,
            pass_count: 2,
            repo_count: 3,
          },
          {
            id: "readme_badges",
            label: "README badge block",
            tier_label: "Report",
            enabled: !preview,
            state: preview ? "preview" : "enabled",
            introduced_in: 2,
            fail_count: 2,
            repo_accepted_count: 1,
            has_target: false,
            pass_count: 1,
            repo_count: 3,
          },
        ],
      },
    ],
  };
}

function renderCatalog() {
  render(
    <MemoryRouter>
      <Catalog />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.previewCalls = [];
  state.acceptCalls = [];
  state.patchCalls = [];
  state.history = [];
  state.syncCalls = [];
  state.impact = null;
  state.toasts = [];
});

describe("Catalog — new checks since your policy", () => {
  it("names each preview check with its group and tier, and labels it instead of a plain toggle", () => {
    state.catalog = catalog(true);
    renderCatalog();
    const notice = screen.getByTestId("new-checks-notice");
    expect(within(notice).getByRole("heading")).toHaveTextContent("1 new check since your policy");
    const row = within(notice).getByTestId("new-check-readme_badges");
    expect(row).toHaveTextContent("README badge block");
    expect(row).toHaveTextContent("Project meta");
    expect(row).toHaveTextContent("Report");
    expect(row).toHaveTextContent("accepted by 1 repo");
    // The catalog row carries the preview label, and no enable switch for it.
    const catalogRow = document.getElementById("check-readme_badges")!;
    expect(within(catalogRow).getByTestId("preview-chip")).toHaveTextContent("Preview · not scored");
    expect(within(catalogRow).queryByRole("switch")).toBeNull();
    expect(catalogRow).toHaveTextContent("fails on 2 repos");
    // The enabled check keeps its switch.
    expect(screen.getByRole("switch", { name: "Disable License present" })).toBeInTheDocument();
  });

  it("shows no notice when the policy covers the whole catalog", () => {
    state.catalog = catalog(false);
    renderCatalog();
    expect(screen.queryByTestId("new-checks-notice")).toBeNull();
    expect(screen.queryByTestId("preview-chip")).toBeNull();
  });

  it("previews the impact before accepting fleet-wide, and applies only on confirm", () => {
    state.catalog = catalog(true);
    renderCatalog();
    const notice = screen.getByTestId("new-checks-notice");
    fireEvent.click(within(notice).getByRole("button", { name: "Accept README badge block into the score" }));

    // The dry run ran; nothing was applied yet.
    expect(state.previewCalls).toEqual([{ body: { scope: "install", check_ids: ["readme_badges"] } }]);
    expect(state.acceptCalls).toEqual([]);
    const dialog = screen.getByRole("dialog");
    const impact = within(dialog).getByTestId("acceptance-impact");
    expect(within(impact).getByTestId("acceptance-impact-counts")).toHaveTextContent(
      "2 repo scores change (3 gain or lose a scored check). Fleet compliance 90% → 88%.",
    );
    expect(impact).toHaveTextContent("api: 90% → 82% (-8 pts)");
    expect(impact).toHaveTextContent("web: 80% → 82% (+2 pts)");
    expect(impact).not.toHaveTextContent("docs:");
    // The repo whose figure stays put says why.
    expect(within(impact).getByTestId("unchanged-same_figure")).toHaveTextContent(
      "1 repo (docs) now score these checks, but the percentage rounds to the same value.",
    );
    expect(impact).toHaveTextContent("catalog version 1 to 2");

    fireEvent.click(within(dialog).getByRole("button", { name: "Accept into score" }));
    expect(state.acceptCalls).toEqual([{ body: { scope: "install", check_ids: ["readme_badges"] } }]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("cancelling the preview changes nothing", () => {
    state.catalog = catalog(true);
    renderCatalog();
    fireEvent.click(
      within(document.getElementById("check-readme_badges")!).getByRole("button", {
        name: "Accept README badge block into the score",
      }),
    );
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    expect(state.acceptCalls).toEqual([]);
    expect(state.patchCalls).toEqual([]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("annotates the score history with each change to the scored set", () => {
    state.catalog = catalog(false);
    state.history = [
      {
        id: 1,
        timestamp: "2026-12-21T01:00:00Z",
        actor: "operator",
        scope: "install",
        policy_id: "default",
        connection_id: null,
        repo_id: null,
        added: ["readme_badges"],
        removed: [],
        catalog_version_before: 1,
        catalog_version_after: 2,
        annotation: "+1 check (readme_badges)",
      },
    ];
    renderCatalog();
    const history = screen.getByTestId("score-history");
    expect(history).toHaveTextContent("+1 check (readme_badges)");
    expect(history).toHaveTextContent("fleet-wide · operator");
  });
});

function repoDetail(accepted: boolean) {
  return {
    id: "api",
    connection_label: "GitHub",
    hygiene_pct: 82,
    pass_count: "9/11",
    score: {
      enabled: 10,
      suppressed: 0,
      denominator: accepted ? 11 : 10,
      numerator: 9,
      verified_pass: 9,
      remediated: 0,
      pending: 0,
      working: 0,
      fail: 1,
      unknown: 0,
      unknown_by_reason: {},
      coverage_pct: 100,
      measured: true,
      unmeasured_reason: null,
      score_pct: 82,
      stale: false,
      preview: accepted ? 0 : 1,
      preview_fail: accepted ? 0 : 1,
      repo_accepted: accepted ? ["readme_badges"] : [],
    },
    check_groups: [
      {
        group: "Project meta",
        checks: [
          {
            id: "readme_badges",
            label: "README badge block",
            status: "fail",
            determination: "fail",
            unknown_reason: null,
            kind: "report",
            tier_label: "Report",
            evidence: "README badges: missing Latest release badge (every repo)",
            policy_state: "preview",
            scored: accepted,
            accepted_scope: accepted ? "repo" : null,
            introduced_in: 2,
          },
        ],
      },
    ],
    score_history: accepted
      ? [
          {
            id: 4,
            timestamp: "2026-12-21T01:00:00Z",
            actor: "operator",
            scope: "repo",
            policy_id: null,
            connection_id: "gh",
            repo_id: "api",
            added: ["readme_badges"],
            removed: [],
            catalog_version_before: null,
            catalog_version_after: null,
            annotation: "+1 check (readme_badges)",
          },
        ]
      : [],
  };
}

function renderRepo() {
  render(
    <MemoryRouter initialEntries={["/repos/gh/api"]}>
      <Routes>
        <Route path="/repos/:connectionId/:id" element={<RepoDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("Repo Detail — preview findings and per-repo acceptance", () => {
  it("labels a preview finding as not scored and counts it apart from the score", () => {
    state.repo = repoDetail(false);
    renderRepo();
    const row = screen.getByTestId("check-row-readme_badges");
    expect(within(row).getByTestId("preview-chip")).toHaveTextContent("Preview · not scored");
    expect(screen.getByTestId("score-preview")).toHaveTextContent("1 preview check not scored (1 failing)");
    expect(screen.getByTestId("score-breakdown")).toHaveTextContent("9 ÷ 10 scored");
  });

  it("accepts a preview check for this repo only after its impact preview", () => {
    state.repo = repoDetail(false);
    renderRepo();
    fireEvent.click(screen.getByRole("button", { name: "Accept README badge block into this repo's score" }));
    const repos = [{ connection_id: "gh", repo_id: "api" }];
    expect(state.previewCalls).toEqual([{ body: { scope: "repo", check_ids: ["readme_badges"], repos } }]);
    expect(state.acceptCalls).toEqual([]);
    expect(screen.getByRole("dialog", { name: "Accept “README badge block” for api" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Accept into score" }));
    expect(state.acceptCalls).toEqual([{ body: { scope: "repo", check_ids: ["readme_badges"], repos } }]);
  });

  it("an accepted check is labelled, can be withdrawn after a preview, and shows in the history", () => {
    state.repo = repoDetail(true);
    renderRepo();
    const row = screen.getByTestId("check-row-readme_badges");
    expect(within(row).getByTestId("preview-chip")).toHaveTextContent("Preview · accepted for this repo");
    expect(screen.getByTestId("score-repo-accepted")).toHaveTextContent("readme_badges");
    expect(screen.queryByTestId("score-preview")).toBeNull();
    expect(screen.getByTestId("score-history")).toHaveTextContent("+1 check (readme_badges)");
    expect(screen.getByTestId("score-history")).toHaveTextContent("this repo · operator");

    fireEvent.click(screen.getByRole("button", { name: "Withdraw README badge block from this repo's score" }));
    const repos = [{ connection_id: "gh", repo_id: "api" }];
    expect(state.previewCalls).toEqual([{ withdraw: true, body: { check_ids: ["readme_badges"], repos } }]);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Withdraw" }));
    expect(state.acceptCalls).toEqual([{ withdraw: true, body: { check_ids: ["readme_badges"], repos } }]);
  });
});

const brief = (pct: number | null, num: number, den: number, reason: string | null = null) => ({
  score_pct: pct,
  measured: pct !== null,
  numerator: num,
  denominator: den,
  unmeasured_reason: reason,
});

// The owner's report: a repo last synced by v0.3.11 has no score yet, accepting every new check
// leaves it without one, and the dialog used to say only "No repo's score changes."
const AWAITING_IMPACT = {
  ...IMPACT,
  repo_count: 1,
  affected_count: 1,
  changed_count: 0,
  awaiting_sync_count: 1,
  repos: [
    {
      connection_id: "gh-pofallon",
      repo_id: "hola-apps",
      added: ["readme_badges"],
      removed: [],
      before: brief(null, 0, 21, "awaiting_evaluation"),
      after: brief(null, 0, 33, "awaiting_evaluation"),
      delta: null,
      score_changes: false,
      no_change_reason: "awaiting_sync",
    },
  ],
  fleet_before: { compliance_pct: null, measured_repo_count: 0 },
  fleet_after: { compliance_pct: null, measured_repo_count: 0 },
};

describe("Accepting when the score cannot move yet", () => {
  it("says the repo has no score until its next sync, instead of an unexplained no change", () => {
    state.catalog = catalog(true);
    state.impact = AWAITING_IMPACT;
    renderCatalog();
    fireEvent.click(
      within(screen.getByTestId("new-checks-notice")).getByRole("button", {
        name: "Accept README badge block into the score",
      }),
    );
    const impact = within(screen.getByRole("dialog")).getByTestId("acceptance-impact");
    expect(within(impact).getByTestId("acceptance-impact-counts")).toHaveTextContent(
      "No repo's score changes (1 gain or lose a scored check). Fleet compliance is not measured, before or after.",
    );
    expect(within(impact).getByTestId("unchanged-awaiting_sync")).toHaveTextContent(
      "1 repo (hola-apps) has no score yet: its last snapshot was taken before this version of Hangar",
    );
    expect(within(impact).getByTestId("unchanged-awaiting_sync")).toHaveTextContent("appears after the next sync");
  });

  it("after the accept, stays open to say so and offers a refresh of that connection", () => {
    state.catalog = catalog(true);
    state.impact = AWAITING_IMPACT;
    renderCatalog();
    fireEvent.click(
      within(screen.getByTestId("new-checks-notice")).getByRole("button", {
        name: "Accept README badge block into the score",
      }),
    );
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Accept into score" }));
    expect(state.acceptCalls).toHaveLength(1);
    // Not closed on a figure that did not move: the dialog names why and what to do.
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByTestId("acceptance-awaiting-sync")).toHaveTextContent(
      "Accepted. 1 repo has no score until its next sync",
    );
    expect(state.syncCalls).toEqual([]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Refresh now" }));
    expect(state.syncCalls).toEqual(["gh-pofallon"]);
    expect(state.toasts).toEqual(["Fleet refreshed"]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes straight away when every affected score moves", () => {
    state.catalog = catalog(true);
    renderCatalog();
    fireEvent.click(
      within(screen.getByTestId("new-checks-notice")).getByRole("button", {
        name: "Accept README badge block into the score",
      }),
    );
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Accept into score" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(state.syncCalls).toEqual([]);
  });
});
