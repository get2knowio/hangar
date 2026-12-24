/* Spec 004 — every score is explainable. The UI renders the SAME hand-calculated fixture the
   backend integration test asserts (frontend/tests/fixtures/explainable_scores.api.json, regenerated
   only by `tests/integration/test_explainable_scores.py --write-golden`), so the numbers an operator
   sees on Overview, Scorecard and Repo Detail cannot drift from what the API computes. */

import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
// The golden is written by the backend test; never edit it by hand.
import goldenJson from "../fixtures/explainable_scores.api.json";

type Golden = {
  overview: { summary: Record<string, unknown>; repos: Record<string, unknown>[] };
  scorecard: Record<string, unknown>;
  repo_detail: Record<string, Record<string, unknown>>;
};

const golden = vi.hoisted(() => ({ current: null as unknown as Golden }));
golden.current = goldenJson as unknown as Golden;

vi.mock("../../src/app/state", () => ({
  useToast: () => ({ show: vi.fn() }),
  useConnection: () => ({ active: "all" }),
}));
vi.mock("../../src/lib/api", () => ({
  useScorecard: () => ({ data: golden.current.scorecard, isLoading: false, isError: false }),
  useProviders: () => ({ data: { connections: [] } }),
  useBulkRuns: () => ({ data: { runs: [], bulk_writes_enabled: true } }),
  useRemediate: () => ({ mutate: vi.fn(), isPending: false }),
  useReconcile: () => ({ mutate: vi.fn(), isPending: false }),
  useRemediationPreview: () => ({ mutate: vi.fn(), isPending: false }),
  remediationError: () => undefined,
  useRepoDetail: (connectionId: string, id: string) => ({
    data: { id, ...golden.current.repo_detail[`${connectionId}/${id}`] },
    isLoading: false,
    isError: false,
  }),
}));

import { RepoTable } from "../../src/components/RepoTable";
import { RepoDetail } from "../../src/screens/RepoDetail";
import { Scorecard } from "../../src/screens/Scorecard";

function renderRepo(connectionId: string, id: string) {
  render(
    <MemoryRouter initialEntries={[`/repos/${connectionId}/${id}`]}>
      <Routes>
        <Route path="/repos/:connectionId/:id" element={<RepoDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("explainable scores — shared hand-calculated fixture", () => {
  it("Scorecard shows the fleet mean of measured repos, and 'not measured' rows as a dash", () => {
    render(
      <MemoryRouter>
        <Scorecard />
      </MemoryRouter>,
    );
    expect(screen.getByText(/70% fleet compliance · mean of 3 measured repos/)).toBeInTheDocument();
    expect(screen.getByText(/0\/5 clear/)).toBeInTheDocument();
    // Five rows: three scored, two (all-suppressed, nothing determined) shown as a dash.
    expect(screen.getByText("83%")).toBeInTheDocument();
    expect(screen.getByText("73%")).toBeInTheDocument();
    // gitea-home/infra is private: secret_scanning and dep_review do not apply there (catalog v3).
    expect(screen.getByText("54%")).toBeInTheDocument();
    const dashes = screen.getAllByText("—");
    expect(dashes).toHaveLength(2);
    expect(dashes.map((d) => d.getAttribute("title"))).toEqual(
      expect.arrayContaining([
        "Not measured: every check suppressed",
        "Not measured: nothing could be determined",
      ]),
    );
  });

  it("the Overview repo table never shows 0% or 100% for an unmeasured repo", () => {
    render(
      <MemoryRouter>
        <RepoTable repos={golden.current.overview.repos as never} />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("not measured")).toHaveLength(2);
    expect(screen.queryByText("0%")).toBeNull();
    expect(screen.queryByText("100%")).toBeNull();
    expect(screen.getByText("83%").closest("[title]")).toHaveAttribute(
      "title",
      // readme_badges (catalog v2, #263) and private_vulnerability_reporting (v3) are preview
      // checks and pinned_deps / release_health do not apply (spec 018): all named, none in the
      // fraction.
      "24 ÷ 29 scored · coverage 97% · 2 suppressed · 2 not applicable · 2 preview, not scored",
    );
  });

  it("Repo Detail explains numerator, denominator, coverage and the unknown reason", () => {
    renderRepo("gh-acme", "api");
    expect(screen.getByText("83%")).toBeInTheDocument();
    const breakdown = screen.getByTestId("score-breakdown");
    expect(within(breakdown).getByText("24 ÷ 29 scored · coverage 97% · 2 not applicable")).toBeInTheDocument();
    // Spec 009: the cooldown PR merged on a LIVE connection but no fresh read has passed it,
    // so it is a failure — never "fixed" — and nothing about it reaches the numerator.
    expect(within(breakdown).getByText("1 fix PR open")).toBeInTheDocument();
    expect(within(breakdown).queryByText(/simulated fix/)).toBeNull();
    expect(within(breakdown).getByText("1 unknown: 1 missing permission")).toBeInTheDocument();
    // The preview check is shown and labelled, and counted apart from the score (#263).
    expect(within(breakdown).getByTestId("score-preview")).toHaveTextContent("2 preview checks not scored");
    expect(within(screen.getByTestId("check-row-readme_badges")).getByTestId("preview-chip")).toHaveTextContent(
      "Preview · not scored",
    );
    // Each finding links to its catalog entry.
    expect(screen.getByRole("link", { name: "license" })).toHaveAttribute("href", "/catalog#check-license");
    expect(screen.getByTestId("determination-license")).toHaveTextContent("Fix PR open");
    expect(screen.getByTestId("determination-cooldown")).toHaveTextContent("Failing");
  });

  it("Repo Detail shows a disabled dependency graph next to a passing dependency-review workflow (#110)", () => {
    renderRepo("gh-labs", "api");
    expect(screen.getByTestId("determination-dependency_graph")).toHaveTextContent("Failing");
    expect(screen.getByTestId("determination-dep_review")).not.toHaveTextContent("Failing");
    expect(screen.getByRole("link", { name: "dependency_graph" })).toHaveAttribute(
      "href",
      "/catalog#check-dependency_graph",
    );
  });

  it("Repo Detail shows checks that do not apply, with the facts behind them (spec 018)", () => {
    renderRepo("gh-acme", "api");
    const row = screen.getByTestId("check-row-pinned_deps");
    expect(within(row).getByTestId("determination-pinned_deps")).toHaveTextContent("Not applicable");
    expect(within(row).getByTestId("applicability-chip")).toHaveTextContent("Not applicable · from repository facts");
    expect(within(row).getByTestId("applicability-detail")).toHaveTextContent("Repositories with a Dockerfile");
    // Never offered a fix, never shown as a pass.
    expect(within(row).queryByText("Pass")).toBeNull();
    const facts = screen.getByTestId("repository-facts");
    expect(within(facts).getByTestId("fact-has_dockerfile")).toHaveTextContent("no");
    expect(within(facts).getByTestId("fact-has_workflows")).toHaveTextContent("yes");
  });

  it("an undetermined fact keeps its checks applicable and unknown (spec 018)", () => {
    renderRepo("gh-labs", "api");
    expect(screen.getByTestId("fact-has_workflows")).toHaveTextContent("undetermined");
    expect(screen.getByTestId("determination-actions_pinned_sha")).toHaveTextContent("Applicability undetermined");
    expect(within(screen.getByTestId("score-breakdown")).getByText(/2 applicability undetermined/)).toBeInTheDocument();
  });

  it("an all-suppressed repo reads 'not measured', not 100%", () => {
    renderRepo("gitea-home", "sandbox");
    expect(screen.getByText("—")).toBeInTheDocument();
    expect(screen.getByText("Not measured: every check suppressed")).toBeInTheDocument();
    expect(screen.queryByText("100%")).toBeNull();
  });
});
