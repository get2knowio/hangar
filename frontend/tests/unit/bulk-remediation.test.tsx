/* Bulk remediation dialog (spec 011): a plan lists every target with its exact change or its
   typed exclusion reason before anything is written; confirm sends exactly that plan; the
   run's controls follow its durable state (resume an interrupted run, retry failed only). */

import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { BulkRun, BulkTarget } from "../../src/lib/api";

const show = vi.fn();
const planMutate = vi.fn();
const actionMutate = vi.fn();
let currentRun: BulkRun | undefined;

vi.mock("../../src/app/state", () => ({ useToast: () => ({ show }) }));
vi.mock("../../src/lib/api", () => ({
  usePlanBulk: () => ({ mutate: planMutate, isPending: false }),
  useBulkAction: () => ({ mutate: actionMutate, isPending: false }),
  useBulkRun: (id: string | null) => ({ data: id ? currentRun : undefined }),
  bulkError: (err: { data?: { detail?: unknown } }) => err?.data?.detail,
}));

import { BulkRemediation } from "../../src/components/BulkRemediation";
import { bulkCounts, targetLine } from "../../src/lib/bulk";

const included = (over: Partial<BulkTarget> = {}): BulkTarget =>
  ({
    seq: 0, connection_id: "acme", connection_label: "gh:acme", repo_id: "api",
    disposition: "included", exclusion_reason: null, state: "pending", outcome: null,
    plan: { check_id: "license", kind: "config_pr", simulated: false, path: "LICENSE", existing: false, settings: [], side_effects: [], plan_digest: "sha256:x" },
    attempts: 0, pr_url: null, deep_link_url: null, detail: null, ...over,
  }) as BulkTarget;

const excluded = (seq: number, repo: string, reason: BulkTarget["exclusion_reason"], over: Partial<BulkTarget> = {}): BulkTarget =>
  ({
    seq, connection_id: "beta", connection_label: "gh:beta", repo_id: repo, disposition: "excluded",
    exclusion_reason: reason, state: "excluded", outcome: null, plan: null, attempts: 0, ...over,
  }) as BulkTarget;

function run(over: Partial<BulkRun> = {}): BulkRun {
  return {
    id: "run1", check_id: "license", check_label: "LICENSE present", kind: "config_pr",
    status: "planned", planned_by: "alice", confirmed_by: null,
    summary: { excluded: 2, pending: 1, running: 0, succeeded: 0, skipped: 0, failed: 0, cancelled: 0 },
    outcomes: {}, total: 3, included: 1, bulk_writes_enabled: true,
    can_confirm: true, can_cancel: true, can_resume: false, can_retry: false,
    targets: [
      included(),
      excluded(1, "docs", "suppressed", { detail: "vendored" }),
      excluded(2, "ro-repo", "read_only", { deep_link_url: "https://example.test/ro-repo/settings" }),
    ],
    ...over,
  } as BulkRun;
}

beforeEach(() => {
  show.mockReset();
  planMutate.mockReset();
  actionMutate.mockReset();
  currentRun = undefined;
});

describe("BulkRemediation", () => {
  it("plans the active connection scope once when opened from the scorecard", () => {
    render(<BulkRemediation checkId="license" label="LICENSE present" connectionIds={["acme"]} onClose={() => {}} />);
    expect(planMutate).toHaveBeenCalledTimes(1);
    expect(planMutate.mock.calls[0][0]).toEqual({ checkId: "license", connectionIds: ["acme"] });
    expect(screen.getByText(/Planning/)).toBeInTheDocument();
  });

  it("shows a refused plan's structured message", () => {
    planMutate.mockImplementation((_v, opts) =>
      opts.onError({ data: { detail: { code: "not_bulk_eligible", message: "nothing to change in bulk" } } }),
    );
    render(<BulkRemediation checkId="two_fa" label="2FA" connectionIds={null} onClose={() => {}} />);
    expect(screen.getByRole("alert")).toHaveTextContent("nothing to change in bulk");
  });

  it("lists each included change and each exclusion with its reason before confirmation", () => {
    currentRun = run();
    render(<BulkRemediation runId="run1" onClose={() => {}} />);
    expect(screen.getByText("Add LICENSE via PR")).toBeInTheDocument();
    expect(screen.getByText("Suppressed in .hangar.json")).toBeInTheDocument();
    expect(screen.getByText(/vendored/)).toBeInTheDocument();
    expect(screen.getByText(/Read-only connection/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute("href", "https://example.test/ro-repo/settings");
    expect(screen.getByText(/Nothing has been written/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm 1 change" }));
    expect(actionMutate.mock.calls[0][0]).toEqual({ runId: "run1", action: "confirm" });
  });

  it("does not offer a confirm when bulk writes are disabled", () => {
    currentRun = run({ bulk_writes_enabled: false, can_confirm: false });
    render(<BulkRemediation runId="run1" onClose={() => {}} />);
    expect(screen.getByRole("button", { name: "Confirm 1 change" })).toBeDisabled();
    expect(screen.getByText(/HANGAR_BULK_WRITES=true to enable/)).toBeInTheDocument();
  });

  it("offers resume for an interrupted run and retry for failed targets only", () => {
    currentRun = run({
      status: "interrupted", can_confirm: false, can_resume: true, can_cancel: false,
      summary: { excluded: 2, pending: 1, running: 0, succeeded: 0, skipped: 0, failed: 0, cancelled: 0 },
      targets: [included({ outcome: "interrupted" })],
    });
    const { unmount } = render(<BulkRemediation runId="run1" onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Resume 1" }));
    expect(actionMutate.mock.calls[0][0]).toEqual({ runId: "run1", action: "resume" });
    unmount();

    currentRun = run({
      status: "completed", confirmed_by: "bob", can_confirm: false, can_cancel: false, can_retry: true,
      summary: { excluded: 2, pending: 0, running: 0, succeeded: 1, skipped: 0, failed: 1, cancelled: 0 },
      targets: [
        included({ state: "succeeded", outcome: "pr_already_open", pr_url: "https://example.test/pr/7" }),
        included({ seq: 3, repo_id: "svc", state: "failed", outcome: "timeout" }),
      ],
    });
    render(<BulkRemediation runId="run1" onClose={() => {}} />);
    expect(screen.getByText("PR already open (not duplicated)")).toBeInTheDocument();
    expect(screen.getByText(/did not answer/)).toBeInTheDocument();
    expect(screen.getByText(/confirmed by bob/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Confirm/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry 1 failed" }));
    expect(actionMutate.mock.calls[1][0]).toEqual({ runId: "run1", action: "retry" });
  });

  it("toasts a refused action's message", () => {
    currentRun = run();
    actionMutate.mockImplementation((_v, opts) =>
      opts.onError({ data: { detail: { code: "plan_expired", message: "This plan is more than an hour old." } } }),
    );
    render(<BulkRemediation runId="run1" onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Confirm 1 change" }));
    expect(show).toHaveBeenCalledWith("This plan is more than an hour old.", "error");
  });
});

describe("bulk labels", () => {
  it("counts from the run's summary, omitting zeros", () => {
    expect(bulkCounts(run())).toBe("1 pending · 2 excluded");
    expect(bulkCounts({ summary: {} })).toBe("no targets");
  });

  it("describes a settings change by its settings", () => {
    const t = included({
      plan: { check_id: "x", kind: "settings_patch", simulated: false, settings: [{ name: "a", label: "Secret scanning", proposed: true }], side_effects: [], plan_digest: "d" },
    } as Partial<BulkTarget>);
    expect(targetLine(t)).toBe("Apply settings: Secret scanning");
  });
});
