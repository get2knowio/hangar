/* Remediation control (spec 009): renders the resolved action for a finding and drives the
   lifecycle through the API. A write fix (Open fix PR / Enable) first shows a preview — the
   exact diff or settings change and its side effects — and only the operator's consent sends
   it, bound to that preview by its digest. An open PR is then checked with the provider:
   merge evidence and a fresh verification are recorded separately, and only the fresh read
   can turn the finding to a pass. On a demo connection every step is labelled simulated.
   Report and Open-in-provider stay available on read-only access (FR-018). */

import { useState } from "react";

import { useToast } from "../app/state";
import {
  type CorrectionPlan,
  type ReconcileResult,
  type RemediationKind,
  type RemediationRecord,
  type RepoCheck,
  remediationError,
  useReconcile,
  useRemediate,
  useRemediationPreview,
} from "../lib/api";

function prLabel(n: number | null | undefined): string {
  return n != null ? `#${n}` : "";
}

/** One line for a reconcile result: what the provider reported, never a pass by itself. */
export function reconcileMessage(r: ReconcileResult, label: string): { text: string; error: boolean } {
  const rec = r.remediation;
  if (rec?.reconcile_error === "provider_unavailable") {
    return { text: `Provider unavailable — nothing changed · ${label}`, error: true };
  }
  if (rec?.simulated && r.state === "fixed") return { text: `Merged (simulated) · ${label}`, error: false };
  switch (r.state) {
    case "verified":
      return { text: `Verified by a fresh read · ${label}`, error: false };
    case "pr_open":
      return { text: `PR still open · ${label}`, error: false };
    case "pr_closed":
      return { text: `PR closed without merging · ${label}`, error: true };
    case "merged":
    case "applied": {
      const v = rec?.verification?.status;
      const what = r.state === "merged" ? "Merged" : "Applied";
      if (v === "unavailable") return { text: `${what} · could not verify yet · ${label}`, error: true };
      return { text: `${what} · still failing on a fresh read · ${label}`, error: true };
    }
    default:
      return { text: `Checked with provider · ${label}`, error: false };
  }
}

/** The remediation record in words: evidence and verification shown separately. */
export function remediationSummary(rec: RemediationRecord | null | undefined): string | null {
  if (!rec || !rec.state) return null;
  const pr = rec.pr_number != null ? `PR #${rec.pr_number}` : "Fix";
  const settings = rec.kind === "settings_patch";
  const parts: string[] = [];
  switch (rec.state) {
    case "pr_open":
      parts.push(`${pr} open`);
      break;
    case "pr_closed":
      parts.push(`${pr} closed without merging`);
      break;
    case "merged":
      parts.push(rec.merge?.state === "merged" ? `${pr} merged` : `${pr} marked merged, not yet read from the provider`);
      break;
    case "applied":
    case "verified":
    case "fixed":
      parts.push(settings ? "Settings applied" : `${pr} merged`);
      break;
    default:
      return null;
  }
  const off = Object.entries(rec.readback ?? {}).filter(([, v]) => v !== true);
  if (off.length > 0) {
    parts.push(`read back: ${off.map(([k, v]) => `${k.replace(/_/g, " ")} ${v === false ? "off" : "unreadable"}`).join(", ")}`);
  }
  const v = rec.verification?.status;
  if (rec.drifted) parts.push("verified earlier, failing now");
  else if (rec.state === "verified") parts.push("verified by a fresh read");
  else if (v === "still_failing") parts.push("still failing on a fresh read");
  else if (v === "unavailable") parts.push("not verified: the provider could not be read");
  else if (rec.state === "merged" || rec.state === "applied") parts.push("not verified yet");
  if (rec.reconcile_error === "provider_unavailable") parts.push("last check: provider unavailable");
  if (rec.simulated) parts.push("simulated — demo connection");
  return parts.join(" · ");
}

export function RemediationStatus({ check }: { check: RepoCheck }) {
  const text = remediationSummary(check.remediation);
  if (!text) return null;
  return (
    <div data-testid={`remediation-${check.id}`} style={{ fontSize: 11, color: "var(--fg-2)", marginTop: 2 }}>
      {text}
    </div>
  );
}

export function RemediationControl({
  connectionId,
  repoId,
  check,
}: {
  connectionId: string;
  repoId: string;
  check: RepoCheck;
}) {
  const remediate = useRemediate(connectionId, repoId);
  const reconcile = useReconcile(connectionId, repoId);
  const preview = useRemediationPreview(connectionId, repoId);
  const [plan, setPlan] = useState<CorrectionPlan | null>(null);
  const { show } = useToast();
  const status = check.status ?? "fail";
  const label = check.label ?? check.id ?? "";

  const runReconcile = () =>
    reconcile.mutate(check.id!, {
      onSuccess: (r) => {
        const m = reconcileMessage(r, label);
        show(m.text, m.error ? "error" : undefined);
      },
      onError: () => show(`Couldn't check with the provider · ${label}`, "error"),
    });

  const reconcileButton = check.secondary_action ? (
    <Button label={check.secondary_action} variant="secondary" onClick={runReconcile} />
  ) : null;

  if (status === "pass") {
    return <Note text="Pass" color="var(--muted)" />;
  }
  if (status === "working") {
    return <Note text="Working…" color="var(--warn)" />;
  }
  if (status === "suppressed") {
    // Opted out via .hangar.json — no remediation offered; the reason shows as evidence.
    return <Note text="Suppressed" color="var(--muted)" />;
  }
  if (status === "pending") {
    return (
      <>
        <a
          href={check.open_pr_url ?? "#"}
          target="_blank"
          rel="noreferrer"
          style={{ fontSize: 12, fontWeight: 600, color: "var(--warn)", whiteSpace: "nowrap", textDecoration: "none" }}
        >
          PR {prLabel(check.open_pr_number)} open ↗
        </a>
        {reconcileButton}
      </>
    );
  }

  // fail / unknown
  const primary = check.primary_action;
  // The kind comes straight from the contract — the UI never infers it from the label.
  const kind: RemediationKind = check.kind ?? "report";
  const isWrite = kind === "config_pr" || kind === "settings_patch";

  const apply = (planDigest?: string) =>
    remediate.mutate(
      { checkId: check.id!, kind, planDigest },
      {
        onSuccess: (r) => {
          setPlan(null);
          const sim = r.simulated ? " (simulated)" : "";
          if (kind === "deep_link") {
            show("Opening provider →");
            if (r.pr_url) window.open(r.pr_url, "_blank");
          } else if (kind === "config_pr") {
            show(r.idempotent_hit ? `PR already open · ${repoId}` : `Opened fix PR${sim} · ${repoId}`);
          } else if (kind === "settings_patch") {
            if (r.partial) show(`Partly applied — see the read-back · ${label}`, "error");
            else if (r.state === "verified") show(`Applied and verified · ${label}`);
            else if (r.simulated) show(`Applied (simulated) · ${label}`);
            else show(`Applied · not verified yet · ${label}`, "error");
          } else {
            show(`Reported · ${label}`);
          }
        },
        onError: (err) => {
          const e = remediationError(err);
          if (e?.code === "plan_changed" && e.plan) {
            setPlan(e.plan); // show the new change; nothing was written
            show(`The change differs from the preview — review it again · ${label}`, "error");
          } else if (e?.code === "content_unsafe") {
            setPlan(null);
            show(`${e.message ?? "Not safe to edit"} · ${label}`, "error");
          } else {
            show(`Remediation failed · ${label}`, "error");
          }
        },
      },
    );

  const open = () => {
    if (!isWrite) {
      apply();
      return;
    }
    preview.mutate(
      { checkId: check.id!, kind },
      {
        onSuccess: (p) => setPlan(p),
        onError: (err) => {
          const e = remediationError(err);
          show(`${e?.message ?? "Couldn't preview the change"} · ${label}`, "error");
        },
      },
    );
  };

  return (
    <>
      {primary ? <Button label={primary} variant="primary" onClick={open} /> : <Note text="Report only" color="var(--muted)" />}
      {reconcileButton}
      {plan && (
        <PreviewDialog
          plan={plan}
          label={label}
          kind={kind}
          busy={remediate.isPending}
          onCancel={() => setPlan(null)}
          onConfirm={() => apply(plan.plan_digest)}
        />
      )}
    </>
  );
}

function PreviewDialog({
  plan,
  label,
  kind,
  busy,
  onCancel,
  onConfirm,
}: {
  plan: CorrectionPlan;
  label: string;
  kind: RemediationKind;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const reusingPr = plan.existing_pr_number != null;
  const confirm = reusingPr ? "Show the open PR" : kind === "settings_patch" ? "Apply these settings" : "Open this PR";
  return (
    <div
      role="dialog"
      aria-label={`Preview: ${label}`}
      style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.45)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 50 }}
    >
      <div style={{ background: "var(--surface)", border: "1px solid var(--border)", borderRadius: 10, padding: 20, width: "min(760px, 92vw)", maxHeight: "86vh", overflow: "auto" }}>
        <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>Preview · {label}</div>
        {plan.simulated && (
          <div style={{ fontSize: 11, color: "var(--warn)", marginBottom: 8 }}>
            Simulated — demo connection; nothing real is read or written.
          </div>
        )}
        {plan.path && (
          <div style={{ fontSize: 12, color: "var(--fg-2)", marginBottom: 8 }}>
            {plan.existing ? "Edits" : "Adds"} <span className="mono">{plan.path}</span> on branch{" "}
            <span className="mono">{plan.branch}</span> → <span className="mono">{plan.base_branch}</span>
            {plan.base_revision ? (
              <>
                {" "}
                at <span className="mono">{plan.base_revision.slice(0, 7)}</span>
              </>
            ) : null}
          </div>
        )}
        {plan.diff && (
          <pre
            data-testid="preview-diff"
            className="mono"
            style={{ fontSize: 11, background: "var(--bg)", border: "1px solid var(--border-2)", borderRadius: 6, padding: 10, overflow: "auto", maxHeight: 320, whiteSpace: "pre" }}
          >
            {plan.diff}
          </pre>
        )}
        {(plan.settings ?? []).length > 0 && (
          <ul data-testid="preview-settings" style={{ fontSize: 12, margin: "6px 0 10px", paddingLeft: 18 }}>
            {(plan.settings ?? []).map((s) => (
              <li key={s.name}>
                {s.label}: {s.current === true ? "on" : s.current === false ? "off" : "unknown"} → {s.proposed ? "on" : "off"}
              </li>
            ))}
          </ul>
        )}
        {(plan.side_effects ?? []).length > 0 && (
          <div style={{ fontSize: 12, marginBottom: 12 }}>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>Side effects</div>
            <ul data-testid="preview-side-effects" style={{ margin: 0, paddingLeft: 18 }}>
              {(plan.side_effects ?? []).map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          </div>
        )}
        <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 12 }}>
          The finding counts as fixed only when a fresh read of the repository shows it passing.
        </div>
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
          <Button label="Cancel" variant="secondary" onClick={onCancel} />
          <Button label={busy ? "Working…" : confirm} variant="primary" onClick={busy ? () => undefined : onConfirm} />
        </div>
      </div>
    </div>
  );
}

function Note({ text, color }: { text: string; color: string }) {
  return <span style={{ fontSize: 12, fontWeight: 600, color, whiteSpace: "nowrap" }}>{text}</span>;
}

function Button({
  label,
  variant,
  onClick,
}: {
  label: string;
  variant: "primary" | "secondary";
  onClick: () => void;
}) {
  const primary = variant === "primary";
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onClick}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") onClick();
      }}
      style={{
        fontSize: 12,
        fontWeight: 600,
        color: primary ? "var(--bg)" : "var(--fg-2)",
        background: primary ? "var(--fg)" : "transparent",
        border: `1px solid ${primary ? "var(--fg)" : "var(--border)"}`,
        borderRadius: 6,
        padding: primary ? "6px 13px" : "6px 12px",
        cursor: "pointer",
        whiteSpace: "nowrap",
        display: "flex",
        alignItems: "center",
        gap: 6,
      }}
    >
      {label}
    </div>
  );
}
