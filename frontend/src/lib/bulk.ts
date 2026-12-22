/* Bulk remediation (spec 011) display helpers: one label per typed reason, outcome and
   status code. The UI renders these codes; it never parses a display string. */

import type {
  BulkExclusionReason,
  BulkOutcome,
  BulkRun,
  BulkRunStatus,
  BulkTarget,
  BulkTargetState,
} from "./api";

export const EXCLUSION_LABEL: Record<BulkExclusionReason, string> = {
  suppressed: "Suppressed in .hangar.json",
  not_applicable: "Check does not apply to this repository",
  not_failing: "Not failing",
  in_flight: "A fix is already in flight",
  read_only: "Read-only connection — open it on the provider",
  pr_already_open: "A Hangar PR is already open",
  credential_unavailable: "Credential unavailable",
  credential_rejected: "Provider rejected the credential — replace it or reconnect",
  preview_failed: "Could not preview the change",
  quota_reserve: "API quota reserved for sync",
  not_found: "Not found",
  over_limit: "Over the per-run limit",
};

export const OUTCOME_LABEL: Record<BulkOutcome, string> = {
  pr_opened: "PR opened",
  pr_reused: "PR opened on the existing review branch",
  pr_already_open: "PR already open (not duplicated)",
  in_flight: "Another fix is being applied — not written",
  settings_applied: "Settings applied — awaiting verification",
  simulated: "Simulated (demo)",
  partial: "Applied partially",
  plan_changed: "Change differs from the plan — not written",
  content_unsafe: "File cannot be edited safely",
  read_only: "Read-only connection",
  permission_revoked: "Write permission revoked",
  permission_denied: "Provider refused the write",
  finding_resolved: "No longer failing",
  suppressed: "Suppressed since planning",
  not_applicable: "No longer applies to this repository",
  connection_removed: "Connection removed",
  repo_removed: "Repository no longer tracked",
  credential_unavailable: "Credential unavailable",
  credential_rejected: "Provider rejected the credential — replace it or reconnect",
  rate_limited: "Provider rate limit",
  quota_reserve: "Deferred — API quota reserved for sync",
  timeout: "Provider did not answer — retry checks before writing",
  provider_error: "Provider error",
  interrupted: "Interrupted by a restart",
  cancelled: "Cancelled",
  error: "Error",
};

export const RUN_STATUS_LABEL: Record<BulkRunStatus, string> = {
  planned: "Planned — awaiting confirmation",
  running: "Running",
  cancelling: "Cancelling",
  completed: "Completed",
  cancelled: "Cancelled",
  interrupted: "Interrupted — resume to continue",
};

export const STATE_LABEL: Record<BulkTargetState, string> = {
  excluded: "excluded",
  pending: "pending",
  running: "running",
  succeeded: "succeeded",
  skipped: "skipped",
  failed: "failed",
  cancelled: "cancelled",
};

const STATE_ORDER: BulkTargetState[] = ["succeeded", "failed", "skipped", "cancelled", "running", "pending", "excluded"];

/** "3 succeeded · 1 failed · 4 excluded" — from the run's durable counts, zeros omitted. */
export function bulkCounts(run: Pick<BulkRun, "summary">): string {
  const s = run.summary ?? {};
  const parts = STATE_ORDER.filter((k) => (s[k] ?? 0) > 0).map((k) => `${s[k]} ${STATE_LABEL[k]}`);
  return parts.join(" · ") || "no targets";
}

/** What a target will change (from its frozen plan), or why it is not a target. */
export function targetLine(t: BulkTarget): string {
  if (t.disposition === "excluded") {
    return t.exclusion_reason ? EXCLUSION_LABEL[t.exclusion_reason] : "Excluded";
  }
  if (t.outcome) return OUTCOME_LABEL[t.outcome];
  const plan = t.plan;
  if (!plan) return "Pending";
  if (plan.kind === "settings_patch") {
    const names = (plan.settings ?? []).map((s) => s.label ?? s.name).filter(Boolean);
    return `Apply settings: ${names.join(", ") || "—"}`;
  }
  return `${plan.existing ? "Edit" : "Add"} ${plan.path ?? "file"} via PR${plan.simulated ? " (simulated)" : ""}`;
}
