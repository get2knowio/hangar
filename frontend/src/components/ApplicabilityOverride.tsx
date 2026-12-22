/* Applicability overrides (spec 018). Whether a check applies to a repository is derived from
   facts observed at sync (has a Dockerfile, has CI workflows, …). An operator can override that
   either way — "does not apply here" or "applies here" — for chosen repos, always with a reason,
   or clear an override to return to the derived answer. Every change opens on its impact
   preview, a dry run that changes nothing; only the operator's confirm applies it
   (Constitution II). A not-applicable check is never a pass: it leaves both the numerator and
   the denominator. */

import { useEffect, useState } from "react";
import { Modal } from "./Modal";
import {
  type CheckApplicability,
  type OverrideImpact,
  type OverridePlan,
  type RepoRef,
  useOverride,
  useOverridePreview,
} from "../lib/api";
import { useToast } from "../app/state";
import { formatPct } from "../lib/status";
import { acceptanceButtonStyle as btn } from "./CheckAcceptance";

export const REASON_MAX = 500;

/** The message of an override error: the API answers `{detail: {code, message}}`. */
export function overrideErrorMessage(error: unknown): string {
  const data = (error as { data?: { detail?: unknown } } | null)?.data;
  const detail = data?.detail;
  if (detail && typeof detail === "object" && "message" in detail) {
    return String((detail as { message: unknown }).message);
  }
  return error instanceof Error ? error.message : String(error);
}

const SOURCE_LABEL: Record<CheckApplicability["source"], string> = {
  universal: "applies everywhere",
  derived: "from repository facts",
  operator: "operator override",
};

/** Small chip naming where a check's applicability came from (derived facts or an override). */
export function ApplicabilityChip({ applicability }: { applicability: CheckApplicability | undefined }) {
  if (!applicability || applicability.source === "universal") return null;
  const na = applicability.decision === "not_applicable";
  const label =
    applicability.source === "operator"
      ? `${na ? "Not applicable" : "Applies"} · operator override`
      : applicability.decision === "undetermined"
        ? "Applicability undetermined"
        : `${na ? "Not applicable" : "Applies"} · ${SOURCE_LABEL.derived}`;
  return (
    <span
      data-testid="applicability-chip"
      title={applicability.evidence}
      style={{
        fontSize: 9,
        fontWeight: 700,
        color: "var(--muted)",
        background: "var(--surface-2)",
        border: "1px solid var(--border)",
        borderRadius: 3,
        padding: "1px 6px",
        textTransform: "uppercase",
        letterSpacing: "0.04em",
        whiteSpace: "nowrap",
      }}
    >
      {label}
    </span>
  );
}

function signed(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return `${n > 0 ? "+" : ""}${n}`;
}

function OverrideImpactSummary({ impact, label }: { impact: OverrideImpact; label: string }) {
  const changed = impact.repos.filter((r) => r.score_changes);
  const shown = changed.slice(0, 8);
  const verb =
    impact.decision === "cleared"
      ? "Clearing the override on"
      : impact.decision === "not_applicable"
        ? "Marking as not applicable:"
        : "Marking as applicable:";
  return (
    <div data-testid="override-impact" style={{ fontSize: 12, lineHeight: 1.55 }}>
      <p style={{ margin: "0 0 8px" }}>
        {verb} <strong>{label}</strong> for {impact.repo_count} repo{impact.repo_count === 1 ? "" : "s"}.
      </p>
      <p data-testid="override-impact-counts" style={{ margin: "0 0 8px" }}>
        {impact.changed_count === 0
          ? "No repo's score changes."
          : `${impact.changed_count} repo score${impact.changed_count === 1 ? "" : "s"} change.`}{" "}
        Fleet compliance {formatPct(impact.fleet_before.compliance_pct)} →{" "}
        {formatPct(impact.fleet_after.compliance_pct)}.
      </p>
      {shown.length > 0 && (
        <ul style={{ margin: "0 0 8px", paddingLeft: 16 }}>
          {shown.map((r) => (
            <li key={`${r.connection_id}/${r.repo_id}`} className="mono" style={{ fontSize: 11 }}>
              {r.repo_id}: {formatPct(r.before.score_pct)} → {formatPct(r.after.score_pct)} ({signed(r.delta)} pts)
            </li>
          ))}
          {changed.length > shown.length && (
            <li style={{ fontSize: 11, color: "var(--muted)" }}>…and {changed.length - shown.length} more</li>
          )}
        </ul>
      )}
    </div>
  );
}

function refKey(r: RepoRef): string {
  return `${r.connection_id}/${r.repo_id}`;
}

/** Choose a decision and a reason, preview the impact, then apply on confirm. Single-repo
    mode names `repos`; multi-repo mode (`candidates`) lets the operator pick which repos.
    With `existing` (or in multi-repo mode) the dialog also offers to clear overrides. */
export function OverrideDialog({
  checkId,
  label,
  repos: fixedRepos = [],
  candidates,
  existing,
  onClose,
}: {
  checkId: string;
  label: string;
  repos?: RepoRef[];
  candidates?: RepoRef[];
  existing?: CheckApplicability["override"];
  onClose: () => void;
}) {
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const repos = candidates ? candidates.filter((r) => picked.has(refKey(r))) : fixedRepos;
  const { show } = useToast();
  const [decision, setDecision] = useState<"applies" | "not_applicable">(
    existing?.decision === "applies" ? "applies" : "not_applicable",
  );
  const [reason, setReason] = useState(existing?.reason ?? "");
  const [plan, setPlan] = useState<OverridePlan | null>(null);
  const preview = useOverridePreview();
  const apply = useOverride();
  const planKey = plan ? JSON.stringify(plan) : "";

  useEffect(() => {
    if (plan) preview.mutate(plan);
    // The plan is fixed once chosen; re-run only if a different plan arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planKey]);

  const trimmed = reason.trim();
  const reasonError =
    trimmed.length === 0 ? "A reason is required." : trimmed.length > REASON_MAX ? `At most ${REASON_MAX} characters.` : null;
  const reposError = repos.length === 0 ? "Choose at least one repo." : null;
  const title = `Applicability of “${label}”`;

  return (
    <Modal onClose={onClose} label={title} width={540}>
      <h2 style={{ margin: "0 0 10px", fontSize: 16, fontWeight: 700 }}>{title}</h2>
      {!plan && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (reasonError || reposError) return;
            setPlan({ body: { check_id: checkId, decision, reason: trimmed, repos } });
          }}
        >
          <fieldset style={{ border: "none", padding: 0, margin: "0 0 10px", fontSize: 12 }}>
            <legend style={{ fontWeight: 600, marginBottom: 6 }}>
              For {repos.length === 1 ? repos[0].repo_id : `${repos.length} repos`}, this check…
            </legend>
            {candidates && (
              <div
                data-testid="override-repo-picker"
                style={{ maxHeight: 160, overflow: "auto", border: "1px solid var(--border)", borderRadius: 6, padding: "6px 10px", marginBottom: 8 }}
              >
                {candidates.map((r) => (
                  <label key={refKey(r)} style={{ display: "block", fontSize: 12 }}>
                    <input
                      type="checkbox"
                      checked={picked.has(refKey(r))}
                      onChange={(e) => {
                        const next = new Set(picked);
                        if (e.target.checked) next.add(refKey(r));
                        else next.delete(refKey(r));
                        setPicked(next);
                      }}
                    />{" "}
                    <span className="mono">{r.repo_id}</span>{" "}
                    <span style={{ color: "var(--muted)", fontSize: 11 }}>{r.connection_id}</span>
                  </label>
                ))}
              </div>
            )}
            <label style={{ display: "block", marginBottom: 4 }}>
              <input
                type="radio"
                name="decision"
                checked={decision === "not_applicable"}
                onChange={() => setDecision("not_applicable")}
              />{" "}
              does not apply (leaves the score; never counted as a pass)
            </label>
            <label style={{ display: "block" }}>
              <input
                type="radio"
                name="decision"
                checked={decision === "applies"}
                onChange={() => setDecision("applies")}
              />{" "}
              applies (scored even where the repository facts say otherwise)
            </label>
          </fieldset>
          <label style={{ display: "block", fontSize: 12, fontWeight: 600 }}>
            Reason
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={REASON_MAX + 50}
              rows={3}
              aria-invalid={reasonError !== null}
              aria-describedby="override-reason-help"
              style={{ display: "block", width: "100%", marginTop: 4, fontFamily: "inherit", fontSize: 12 }}
            />
          </label>
          <div id="override-reason-help" style={{ fontSize: 11, color: reasonError ? "var(--fail)" : "var(--muted)", marginTop: 2 }}>
            {reasonError ?? "Recorded with the override and shown wherever the check is."}
          </div>
          <div style={{ display: "flex", justifyContent: "space-between", gap: 8, marginTop: 16 }}>
            <div>
              {(existing || candidates) && (
                <button
                  type="button"
                  disabled={reposError !== null}
                  onClick={() => setPlan({ clear: true, body: { check_id: checkId, repos } })}
                  style={{ ...btn, background: "transparent", color: "var(--fg-2)", border: "1px solid var(--border)" }}
                >
                  {candidates ? "Clear overrides…" : "Clear override…"}
                </button>
              )}
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                onClick={onClose}
                style={{ ...btn, background: "transparent", color: "var(--fg-2)", border: "1px solid var(--border)" }}
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={reasonError !== null || reposError !== null}
                style={{
                  ...btn,
                  background: "var(--fg)",
                  color: "var(--surface)",
                  border: "1px solid var(--fg)",
                  opacity: reasonError || reposError ? 0.5 : 1,
                }}
              >
                Preview impact
              </button>
            </div>
          </div>
        </form>
      )}
      {plan && (
        <>
          {preview.isPending && (
            <div role="status" style={{ fontSize: 12, color: "var(--muted)" }}>
              Working out which scores would change…
            </div>
          )}
          {preview.isError && (
            <div role="alert" style={{ fontSize: 12, color: "var(--fail)" }}>
              Couldn't preview this change: {overrideErrorMessage(preview.error)}
            </div>
          )}
          {preview.data && <OverrideImpactSummary impact={preview.data} label={label} />}
          {apply.isError && (
            <div role="alert" style={{ fontSize: 12, color: "var(--fail)", marginTop: 8 }}>
              {overrideErrorMessage(apply.error)}
            </div>
          )}
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 16 }}>
            <button
              type="button"
              onClick={() => setPlan(null)}
              style={{ ...btn, background: "transparent", color: "var(--fg-2)", border: "1px solid var(--border)" }}
            >
              Back
            </button>
            <button
              type="button"
              onClick={() =>
                apply.mutate(plan, {
                  onSuccess: onClose,
                  onError: (e) => show(`Couldn't change applicability · ${overrideErrorMessage(e)}`, "error"),
                })
              }
              disabled={!preview.data || apply.isPending}
              style={{
                ...btn,
                background: "var(--fg)",
                color: "var(--surface)",
                border: "1px solid var(--fg)",
                opacity: !preview.data || apply.isPending ? 0.5 : 1,
              }}
            >
              {plan.clear ? "Clear override" : "Apply override"}
            </button>
          </div>
        </>
      )}
    </Modal>
  );
}
