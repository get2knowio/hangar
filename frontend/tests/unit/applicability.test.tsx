/* Check applicability (spec 018). A check that does not apply to a repository is shown as
   "Not applicable" — never a pass, never a fail — with the repository facts or the operator
   override behind it. Overriding applicability, from Repo Detail (one repo) or the catalog
   (chosen repos), needs a reason, opens on the impact preview (a dry run) and applies only on
   the operator's confirm; a refused change is reported, never shown as a success. */

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

type Plan = { clear?: boolean; body: Record<string, unknown> };

const state = vi.hoisted(() => ({
  catalog: null as unknown,
  repo: null as unknown,
  previewCalls: [] as Plan[],
  applyCalls: [] as Plan[],
  applyError: null as unknown,
  toasts: [] as [string, string | undefined][],
}));

const IMPACT = {
  check_id: "pinned_deps",
  decision: "not_applicable",
  repo_count: 1,
  affected_count: 1,
  changed_count: 1,
  repos: [
    {
      connection_id: "gh",
      repo_id: "api",
      added: [],
      removed: ["pinned_deps"],
      before: { score_pct: 80, measured: true, numerator: 8, denominator: 10 },
      after: { score_pct: 89, measured: true, numerator: 8, denominator: 9 },
      delta: 9,
      score_changes: true,
    },
  ],
  fleet_before: { compliance_pct: 80, measured_repo_count: 1 },
  fleet_after: { compliance_pct: 89, measured_repo_count: 1 },
};

vi.mock("../../src/lib/api", async () => {
  const React = await import("react");
  return {
    useCatalog: () => ({ data: state.catalog, isLoading: false, isError: false, refetch: vi.fn() }),
    usePolicyPatch: () => ({ mutate: vi.fn() }),
    useScoreHistory: () => ({ data: { events: [] } }),
    useScorecard: () => ({
      data: {
        rows: [
          { connection_id: "gh", repo_id: "api" },
          { connection_id: "gh", repo_id: "web" },
          { connection_id: "gitea", repo_id: "api" },
        ],
      },
    }),
    useAcceptancePreview: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
    useAcceptance: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
    useOverridePreview: () => {
      const [plan, setPlan] = React.useState<Plan | null>(null);
      return {
        mutate: (p: Plan) => {
          state.previewCalls.push(p);
          setPlan(p);
        },
        data: plan ? { ...IMPACT, decision: plan.clear ? "cleared" : plan.body.decision } : undefined,
        isPending: false,
        isError: false,
      };
    },
    useOverride: () => {
      const [error, setError] = React.useState<unknown>(null);
      return {
        mutate: (p: Plan, opts?: { onSuccess?: () => void; onError?: (e: unknown) => void }) => {
          state.applyCalls.push(p);
          if (state.applyError) {
            setError(state.applyError);
            opts?.onError?.(state.applyError);
          } else {
            opts?.onSuccess?.();
          }
        },
        isPending: false,
        isError: error !== null,
        error,
      };
    },
    useRepoDetail: () => ({ data: state.repo, isLoading: false, isError: false }),
    useRemediate: () => ({ mutate: vi.fn(), isPending: false }),
    useReconcile: () => ({ mutate: vi.fn(), isPending: false }),
    useRemediationPreview: () => ({ mutate: vi.fn(), isPending: false }),
    remediationError: () => undefined,
  };
});
vi.mock("../../src/app/state", () => ({
  useToast: () => ({ show: (text: string, kind?: string) => state.toasts.push([text, kind]) }),
  useConnection: () => ({ active: "all" }),
}));

import { Catalog } from "../../src/screens/Catalog";
import { RepoDetail } from "../../src/screens/RepoDetail";

const RULE = { any_of: ["has_dockerfile"], description: "Repositories with a Dockerfile at the root" };

function check(id: string, label: string, extra: Record<string, unknown>) {
  return { id, label, tier_label: "Report", scored: true, policy_state: "enabled", accepted_scope: null, ...extra };
}

function repo(override: Record<string, unknown> | null = null) {
  return {
    id: "api",
    connection_label: "GitHub",
    description: "",
    hygiene_pct: 80,
    pass_count: "8/10",
    ci: "pass",
    open_prs: 0,
    pull_requests: [],
    alerts: [],
    score: {
      measured: true, numerator: 8, denominator: 10, coverage_pct: 100, not_applicable: 1,
      unknown: 1, unknown_by_reason: { applicability_undetermined: 1 }, pending: 0, remediated: 0,
      repo_accepted: [], preview: 0, stale: false,
    },
    traits: [
      { id: "has_dockerfile", label: "Has a Dockerfile", description: "", value: false, evidence: "No Dockerfile in the tree at abc1234", reason: null },
      { id: "has_workflows", label: "Has CI workflows", description: "", value: null, evidence: "The workflows listing could not be read", reason: "missing_permission" },
    ],
    check_groups: [
      {
        group: "Supply chain",
        checks: [
          check("pinned_deps", "Docker base images pinned", {
            status: "not_applicable",
            determination: "not_applicable",
            evidence: "No Dockerfile in the tree at abc1234",
            applicability: override
              ? { decision: "not_applicable", source: "operator", evidence: "", reason: null, rule: RULE, override }
              : { decision: "not_applicable", source: "derived", evidence: "No Dockerfile in the tree at abc1234", reason: null, rule: RULE, override: null },
          }),
          check("actions_pinned_sha", "Actions pinned to SHA", {
            status: "unknown",
            determination: "unknown",
            unknown_reason: "applicability_undetermined",
            evidence: "",
            applicability: {
              decision: "undetermined", source: "derived", evidence: "The workflows listing could not be read",
              reason: "missing_permission", rule: { any_of: ["has_workflows"], description: "Repositories with CI workflows" }, override: null,
            },
          }),
          check("license", "License present", {
            status: "pass",
            determination: "verified_pass",
            evidence: "LICENSE",
            applicability: { decision: "applies", source: "universal", evidence: "", reason: null, rule: null, override: null },
          }),
        ],
      },
    ],
    score_history: [],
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

beforeEach(() => {
  state.previewCalls = [];
  state.applyCalls = [];
  state.applyError = null;
  state.toasts = [];
  state.repo = repo();
});

describe("Repo Detail — a check that does not apply", () => {
  it("is shown as not applicable with its facts, its source and no fix action", () => {
    renderRepo();
    const row = screen.getByTestId("check-row-pinned_deps");
    expect(within(row).getByTestId("determination-pinned_deps")).toHaveTextContent("Not applicable");
    expect(within(row).getByTestId("applicability-chip")).toHaveTextContent("Not applicable · from repository facts");
    expect(within(row).getByTestId("applicability-detail")).toHaveTextContent(
      "Applies to: Repositories with a Dockerfile at the root. No Dockerfile in the tree at abc1234",
    );
    expect(within(row).getByText("Not applicable:")).toBeInTheDocument(); // screen-reader status
    expect(within(row).queryByText("Pass")).toBeNull();
    expect(within(row).getByRole("button", { name: "Applicability of Docker base images pinned on this repo" })).toBeInTheDocument();
    // A universal check shows no chip and offers no applicability action.
    const universal = screen.getByTestId("check-row-license");
    expect(within(universal).queryByTestId("applicability-chip")).toBeNull();
    expect(within(universal).queryByRole("button", { name: /Applicability of/ })).toBeNull();
  });

  it("explains the score as scored and not applicable, and lists the repository facts", () => {
    renderRepo();
    const breakdown = screen.getByTestId("score-breakdown");
    expect(within(breakdown).getByText("8 ÷ 10 scored · coverage 100% · 1 not applicable")).toBeInTheDocument();
    expect(breakdown).toHaveTextContent("1 unknown: 1 applicability undetermined");
    const facts = screen.getByTestId("repository-facts");
    expect(within(facts).getByTestId("fact-has_dockerfile")).toHaveTextContent("Has a Dockerfile");
    expect(within(facts).getByTestId("fact-has_dockerfile")).toHaveTextContent("no");
    expect(within(facts).getByTestId("fact-has_workflows")).toHaveTextContent("undetermined");
    expect(within(facts).getByTestId("fact-has_workflows")).toHaveTextContent("(missing permission)");
  });

  it("an undetermined fact keeps the check applicable and unknown", () => {
    renderRepo();
    const row = screen.getByTestId("check-row-actions_pinned_sha");
    expect(within(row).getByTestId("determination-actions_pinned_sha")).toHaveTextContent("Applicability undetermined");
    expect(within(row).getByTestId("applicability-chip")).toHaveTextContent("Applicability undetermined");
  });

  it("shows an operator override with who set it and why", () => {
    state.repo = repo({ decision: "not_applicable", reason: "Built elsewhere", by: "ops@example.com", at: "2026-12-21T00:00:00Z" });
    renderRepo();
    const row = screen.getByTestId("check-row-pinned_deps");
    expect(within(row).getByTestId("applicability-chip")).toHaveTextContent("Not applicable · operator override");
    expect(within(row).getByTestId("applicability-detail")).toHaveTextContent(
      "Operator override by ops@example.com: “Built elsewhere”",
    );
  });
});

describe("Applicability override dialog", () => {
  function openFromRepo() {
    renderRepo();
    fireEvent.click(screen.getByRole("button", { name: "Applicability of Docker base images pinned on this repo" }));
    return screen.getByRole("dialog");
  }

  it("requires a reason before anything is previewed", () => {
    const dialog = openFromRepo();
    const preview = within(dialog).getByRole("button", { name: "Preview impact" });
    expect(preview).toBeDisabled();
    expect(dialog).toHaveTextContent("A reason is required.");
    fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "   " } });
    expect(preview).toBeDisabled();
    fireEvent.click(preview);
    expect(state.previewCalls).toEqual([]);
  });

  it("previews the impact before confirming, and applies only on confirm", () => {
    const dialog = openFromRepo();
    fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "  Built in the platform repo  " } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Preview impact" }));
    const body = { check_id: "pinned_deps", decision: "not_applicable", reason: "Built in the platform repo", repos: [{ connection_id: "gh", repo_id: "api" }] };
    expect(state.previewCalls).toEqual([{ body }]);
    expect(state.applyCalls).toEqual([]);
    const impact = within(screen.getByRole("dialog")).getByTestId("override-impact");
    expect(impact).toHaveTextContent("Marking as not applicable: Docker base images pinned for 1 repo.");
    expect(impact).toHaveTextContent("api: 80% → 89% (+9 pts)");
    expect(impact).toHaveTextContent("Fleet compliance 80% → 89%.");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Apply override" }));
    expect(state.applyCalls).toEqual([{ body }]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("offers to clear an existing override", () => {
    state.repo = repo({ decision: "not_applicable", reason: "Built elsewhere", by: "ops", at: "2026-12-21T00:00:00Z" });
    const dialog = openFromRepo();
    fireEvent.click(within(dialog).getByRole("button", { name: "Clear override…" }));
    expect(state.previewCalls).toEqual([{ clear: true, body: { check_id: "pinned_deps", repos: [{ connection_id: "gh", repo_id: "api" }] } }]);
    expect(within(screen.getByRole("dialog")).getByTestId("override-impact")).toHaveTextContent("Clearing the override on");
  });

  it("reports a refused change as an error, never a success", () => {
    state.applyError = Object.assign(new Error("[object Object]"), {
      status: 422,
      data: { detail: { code: "no_rule", message: "license applies to every repository" } },
    });
    const dialog = openFromRepo();
    fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "why" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Preview impact" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Apply override" }));
    expect(state.toasts).toEqual([["Couldn't change applicability · license applies to every repository", "error"]]);
    expect(within(screen.getByRole("dialog")).getByRole("alert")).toHaveTextContent("license applies to every repository");
  });
});

describe("Catalog — applies to and overrides", () => {
  beforeEach(() => {
    state.catalog = {
      enabled_count: 2,
      total_count: 2,
      catalog_version: 2,
      baseline_catalog_version: 1,
      policy_catalog_version: 2,
      preview_count: 0,
      new_checks: [],
      groups: [
        {
          group: "Supply chain",
          checks: [
            {
              id: "pinned_deps", label: "Docker base images pinned", tier_label: "Report", enabled: true, state: "enabled",
              introduced_in: 1, has_target: false, pass_count: 1, repo_count: 2, applies_when: RULE,
              not_applicable_count: 3, override_count: 1,
            },
            {
              id: "license", label: "License present", tier_label: "Report", enabled: true, state: "enabled",
              introduced_in: 1, has_target: false, pass_count: 5, repo_count: 5, applies_when: null,
              not_applicable_count: 0, override_count: 0,
            },
          ],
        },
      ],
    };
  });

  it("states which repositories each check applies to, with its counts", () => {
    render(<MemoryRouter><Catalog /></MemoryRouter>);
    expect(screen.getByTestId("applies-to-pinned_deps")).toHaveTextContent(
      "Applies to: Repositories with a Dockerfile at the root · not applicable on 3 repos · 1 operator override",
    );
    expect(screen.getByTestId("applies-to-license")).toHaveTextContent("Applies to: every repository");
  });

  it("overrides for chosen repos: the request names exactly the repos picked", () => {
    render(<MemoryRouter><Catalog /></MemoryRouter>);
    fireEvent.click(screen.getByRole("button", { name: "Applicability overrides for Docker base images pinned" }));
    const dialog = screen.getByRole("dialog");
    const picker = within(dialog).getByTestId("override-repo-picker");
    fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "Images built centrally" } });
    // No repo chosen yet: nothing can be previewed.
    expect(within(dialog).getByRole("button", { name: "Preview impact" })).toBeDisabled();
    const boxes = within(picker).getAllByRole("checkbox");
    fireEvent.click(boxes[0]);
    fireEvent.click(boxes[2]);
    fireEvent.click(within(dialog).getByRole("radio", { name: /applies \(scored/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Preview impact" }));
    expect(state.previewCalls).toEqual([
      {
        body: {
          check_id: "pinned_deps",
          decision: "applies",
          reason: "Images built centrally",
          repos: [
            { connection_id: "gh", repo_id: "api" },
            { connection_id: "gitea", repo_id: "api" },
          ],
        },
      },
    ]);
    expect(state.applyCalls).toEqual([]);
  });
});
