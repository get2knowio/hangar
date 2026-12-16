/* RemediationControl (spec 009): the right affordance per finding status, a preview before
   any write with consent bound to its digest, "Check with provider" instead of a local
   "Mark merged", and a record that reports merge evidence and verification separately —
   never a pass from a click. */

import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const show = vi.fn();
const remediateMutate = vi.fn();
const previewMutate = vi.fn();
const reconcileMutate = vi.fn();

vi.mock("../../src/app/state", () => ({ useToast: () => ({ show }) }));
vi.mock("../../src/lib/api", () => ({
  useRemediate: () => ({ mutate: remediateMutate, isPending: false }),
  useRemediationPreview: () => ({ mutate: previewMutate, isPending: false }),
  useReconcile: () => ({ mutate: reconcileMutate, isPending: false }),
  remediationError: (err: { data?: { detail?: unknown } }) => err?.data?.detail,
}));

import {
  RemediationControl,
  reconcileMessage,
  remediationSummary,
} from "../../src/components/RemediationControl";
import type { CorrectionPlan, ReconcileResult, RemediationRecord, RepoCheck } from "../../src/lib/api";

function renderCheck(check: Partial<RepoCheck>) {
  render(
    <RemediationControl
      connectionId="c1"
      repoId="r1"
      check={{ id: "dependabot_alerts", label: "Dependabot alerts", ...check } as RepoCheck}
    />,
  );
}

const PLAN = {
  check_id: "security_md",
  kind: "config_pr",
  simulated: false,
  path: "SECURITY.md",
  branch: "hangar/security_md",
  base_branch: "main",
  base_revision: "abcdef1234",
  existing: false,
  diff: "--- /dev/null\n+++ b/SECURITY.md\n+# Security policy\n",
  settings: [],
  side_effects: ["Requests reviews from the repository owner."],
  plan_digest: "d1",
} as unknown as CorrectionPlan;

const FAILING_PR = {
  id: "security_md",
  label: "SECURITY.md",
  status: "fail",
  primary_action: "Open fix PR",
  kind: "config_pr",
} as Partial<RepoCheck>;

beforeEach(() => {
  show.mockReset();
  remediateMutate.mockReset();
  previewMutate.mockReset();
  reconcileMutate.mockReset();
});

describe("RemediationControl — statuses", () => {
  it("shows a muted 'Suppressed' note and offers no action button", () => {
    renderCheck({ status: "suppressed" });
    expect(screen.getByText("Suppressed")).toBeInTheDocument();
    expect(screen.queryByText(/enable|open fix pr|open in/i)).toBeNull();
  });

  it("still offers a primary action for a plain failing check", () => {
    renderCheck({ status: "fail", primary_action: "Enable", kind: "settings_patch" });
    expect(screen.getByText("Enable")).toBeInTheDocument();
  });

  it("a pending PR offers 'Check with provider', which reconciles — never a local merge", () => {
    renderCheck({ status: "pending", open_pr_number: 7, open_pr_url: "u", secondary_action: "Check with provider" });
    expect(screen.queryByText(/mark merged/i)).toBeNull();
    fireEvent.click(screen.getByText("Check with provider"));
    expect(reconcileMutate).toHaveBeenCalledWith("dependabot_alerts", expect.anything());
  });

  it("a read-only finding keeps deep-link working without a preview", () => {
    renderCheck({ status: "fail", primary_action: "Open in GitHub ↗", kind: "deep_link" });
    fireEvent.click(screen.getByText("Open in GitHub ↗"));
    expect(previewMutate).not.toHaveBeenCalled();
    expect(remediateMutate).toHaveBeenCalledWith(
      { checkId: "dependabot_alerts", kind: "deep_link", planDigest: undefined },
      expect.anything(),
    );
  });
});

describe("RemediationControl — preview and consent", () => {
  it("a write fix previews first and sends the previewed digest on consent", () => {
    previewMutate.mockImplementation((_vars, opts) => opts.onSuccess(PLAN));
    renderCheck(FAILING_PR);
    fireEvent.click(screen.getByText("Open fix PR"));
    expect(remediateMutate).not.toHaveBeenCalled(); // opening the preview writes nothing
    expect(screen.getByTestId("preview-diff")).toHaveTextContent("+# Security policy");
    expect(screen.getByTestId("preview-side-effects")).toHaveTextContent("Requests reviews");
    fireEvent.click(screen.getByText("Open this PR"));
    expect(remediateMutate).toHaveBeenCalledWith(
      { checkId: "security_md", kind: "config_pr", planDigest: "d1" },
      expect.anything(),
    );
  });

  it("a changed plan replaces the preview instead of writing", () => {
    previewMutate.mockImplementation((_vars, opts) => opts.onSuccess(PLAN));
    const changed = { ...PLAN, diff: "+# Security policy v2\n", plan_digest: "d2" };
    remediateMutate.mockImplementation((_vars, opts) =>
      opts.onError({ data: { detail: { code: "plan_changed", plan: changed } } }),
    );
    renderCheck(FAILING_PR);
    fireEvent.click(screen.getByText("Open fix PR"));
    fireEvent.click(screen.getByText("Open this PR"));
    expect(screen.getByTestId("preview-diff")).toHaveTextContent("v2");
    expect(show).toHaveBeenCalledWith(expect.stringMatching(/differs from the preview/), "error");
  });

  it("the settings preview lists both settings with their current values", () => {
    const plan = {
      ...PLAN,
      kind: "settings_patch",
      path: null,
      diff: null,
      settings: [
        { name: "dependabot_alerts", label: "Dependabot alerts", current: false, proposed: true },
        { name: "dependabot_security_updates", label: "Dependabot security updates", current: null, proposed: true },
      ],
    } as unknown as CorrectionPlan;
    previewMutate.mockImplementation((_vars, opts) => opts.onSuccess(plan));
    renderCheck({ status: "fail", primary_action: "Enable", kind: "settings_patch" });
    fireEvent.click(screen.getByText("Enable"));
    const list = screen.getByTestId("preview-settings");
    expect(list).toHaveTextContent("Dependabot alerts: off → on");
    expect(list).toHaveTextContent("Dependabot security updates: unknown → on");
    expect(screen.getByText("Apply these settings")).toBeInTheDocument();
  });

  it("an applied-but-unverified settings write is not reported as a success", () => {
    previewMutate.mockImplementation((_vars, opts) => opts.onSuccess({ ...PLAN, kind: "settings_patch" }));
    remediateMutate.mockImplementation((_vars, opts) =>
      opts.onSuccess({ state: "applied", partial: false, simulated: false }),
    );
    renderCheck({ status: "fail", primary_action: "Enable", kind: "settings_patch" });
    fireEvent.click(screen.getByText("Enable"));
    fireEvent.click(screen.getByText("Apply these settings"));
    expect(show).toHaveBeenCalledWith(expect.stringMatching(/not verified yet/), "error");
  });
});

describe("remediation record wording", () => {
  const rec = (r: Partial<RemediationRecord>) => ({ kind: "config_pr", pr_number: 9, ...r }) as RemediationRecord;

  it("separates merge evidence from verification", () => {
    expect(remediationSummary(rec({ state: "merged", merge: { state: "merged" } }))).toBe(
      "PR #9 merged · not verified yet",
    );
    expect(
      remediationSummary(rec({ state: "merged", merge: { state: "merged" }, verification: { status: "still_failing" } })),
    ).toBe("PR #9 merged · still failing on a fresh read");
    expect(remediationSummary(rec({ state: "verified" }))).toBe("PR #9 merged · verified by a fresh read");
    expect(remediationSummary(rec({ state: "verified", drifted: true }))).toMatch(/failing now/);
    expect(remediationSummary(rec({ state: "pr_closed" }))).toBe("PR #9 closed without merging");
  });

  it("labels demo records simulated and reports a partial read-back", () => {
    expect(remediationSummary(rec({ state: "fixed", simulated: true }))).toMatch(/simulated — demo connection$/);
    expect(
      remediationSummary(
        rec({
          kind: "settings_patch",
          state: "applied",
          readback: { dependabot_alerts: true, dependabot_security_updates: false },
        }),
      ),
    ).toBe("Settings applied · read back: dependabot security updates off · not verified yet");
  });

  it("only a verified state is announced as verified", () => {
    const r = (state: string, extra: Partial<RemediationRecord> = {}) =>
      reconcileMessage({ state, remediation: { ...extra } } as unknown as ReconcileResult, "X");
    expect(r("verified").error).toBe(false);
    expect(r("merged").text).toMatch(/still failing/);
    expect(r("merged", { verification: { status: "unavailable" } }).text).toMatch(/could not verify/);
    expect(r("pr_open", { reconcile_error: "provider_unavailable" }).text).toMatch(/Provider unavailable/);
  });
});
