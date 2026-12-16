/* Bulk remediation (spec 011, experimental): plan → review → confirm → progress.
   Planning previews every repository in the connection scope and freezes the result; the
   operator sees each included target's exact change and each excluded one's reason before
   anything is written. Confirm executes exactly that plan. Progress, cancel, resume and
   retry-failed all read the durable run, so the counts are the same after a restart. */

import { useEffect, useState } from "react";
import { useToast } from "../app/state";
import {
  type BulkAction,
  type BulkRun,
  type BulkTarget,
  bulkError,
  useBulkAction,
  useBulkRun,
  usePlanBulk,
} from "../lib/api";
import { RUN_STATUS_LABEL, bulkCounts, targetLine } from "../lib/bulk";
import { Modal } from "./Modal";

type Props = {
  onClose: () => void;
} & ({ checkId: string; label: string; connectionIds: string[] | null; runId?: undefined } | {
  runId: string; checkId?: undefined; label?: undefined; connectionIds?: undefined;
});

function errorText(err: unknown, fallback: string): string {
  return bulkError(err)?.message ?? fallback;
}

export function BulkRemediation(props: Props) {
  const { show } = useToast();
  const plan = usePlanBulk();
  const action = useBulkAction();
  const [runId, setRunId] = useState<string | null>(props.runId ?? null);
  const [planError, setPlanError] = useState<string | null>(null);
  const runQuery = useBulkRun(runId);
  const run = runQuery.data;

  const { checkId, connectionIds } = props;
  const planMutate = plan.mutate;
  useEffect(() => {
    if (props.runId || !checkId) return;
    planMutate(
      { checkId, connectionIds: connectionIds ?? null },
      {
        onSuccess: (r) => setRunId(r.id),
        onError: (err) => setPlanError(errorText(err, "Could not plan the bulk run.")),
      },
    );
    // Plan once per open; the scope is fixed for the dialog's lifetime.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const act = (a: BulkAction) => {
    if (!run) return;
    action.mutate(
      { runId: run.id, action: a },
      { onError: (err) => show(errorText(err, `Could not ${a} the run.`), "error") },
    );
  };

  const title = run?.check_label ?? props.label ?? "Bulk remediation";
  const busy = plan.isPending || action.isPending;

  return (
    <Modal onClose={props.onClose} label={`Bulk remediation: ${title}`} width={640}>
      <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 4 }}>
        <div style={{ fontSize: 15, fontWeight: 700 }}>Remediate “{title}” in bulk</div>
        <span
          className="mono"
          style={{ fontSize: 9, border: "1px solid var(--border)", borderRadius: 3, padding: "1px 5px", color: "var(--muted)" }}
        >
          EXPERIMENTAL
        </span>
      </div>
      {planError && (
        <p role="alert" style={{ fontSize: 13, color: "var(--fail)" }}>
          {planError}
        </p>
      )}
      {!run && !planError && (
        <p style={{ fontSize: 13, color: "var(--muted)" }}>Planning — previewing every repository in scope…</p>
      )}
      {run && <RunBody run={run} />}
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 14 }}>
        <Btn onClick={props.onClose}>Close</Btn>
        {run?.can_cancel && (
          <Btn onClick={() => act("cancel")} disabled={busy || run.status === "cancelling"}>
            {run.status === "planned" ? "Discard plan" : run.status === "interrupted" ? "Discard pending" : "Cancel run"}
          </Btn>
        )}
        {run?.can_resume && (
          <Btn primary onClick={() => act("resume")} disabled={busy}>
            Resume {run.summary?.pending ?? 0}
          </Btn>
        )}
        {run?.can_retry && (
          <Btn primary onClick={() => act("retry")} disabled={busy}>
            Retry {run.summary?.failed ?? 0} failed
          </Btn>
        )}
        {run?.status === "planned" && (
          <Btn primary onClick={() => act("confirm")} disabled={busy || !run.can_confirm}>
            {action.isPending ? "Starting…" : `Confirm ${run.summary?.pending ?? 0} change${run.summary?.pending === 1 ? "" : "s"}`}
          </Btn>
        )}
      </div>
    </Modal>
  );
}

function RunBody({ run }: { run: BulkRun }) {
  const targets = run.targets ?? [];
  const included = targets.filter((t) => t.disposition === "included");
  const excluded = targets.filter((t) => t.disposition === "excluded");
  return (
    <div>
      <p style={{ fontSize: 13, margin: "0 0 4px" }}>
        <strong>{RUN_STATUS_LABEL[run.status]}</strong> · {bulkCounts(run)}
      </p>
      {run.status === "planned" && (
        <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 10px" }}>
          {run.bulk_writes_enabled
            ? run.can_confirm
              ? "Nothing has been written. Confirm applies exactly these changes, one repository at a time per connection; each is re-checked first and a changed plan is not written."
              : (run.included ?? 0) === 0
                ? "There is nothing to change."
                : "This plan has expired — close and plan again."
            : "Bulk writes are off on this instance (the beta default; set HANGAR_BULK_WRITES=true to enable). Fix repositories one at a time from their pages."}
        </p>
      )}
      {run.confirmed_by && (
        <p style={{ fontSize: 11, color: "var(--muted)", margin: "0 0 10px" }}>
          Planned by {run.planned_by} · confirmed by {run.confirmed_by}
        </p>
      )}
      <Section title={`Included (${included.length})`} targets={included} />
      <Section title={`Excluded (${excluded.length})`} targets={excluded} muted />
    </div>
  );
}

function Section({ title, targets, muted }: { title: string; targets: BulkTarget[]; muted?: boolean }) {
  if (targets.length === 0) return null;
  return (
    <div style={{ marginTop: 8 }}>
      <div style={{ fontSize: 10, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--muted)", marginBottom: 4 }}>
        {title}
      </div>
      <ul aria-label={title} style={{ listStyle: "none", margin: 0, padding: 0, maxHeight: 220, overflow: "auto" }}>
        {targets.map((t) => (
          <li
            key={t.seq}
            data-state={t.state}
            style={{ display: "flex", gap: 8, fontSize: 12, padding: "4px 0", borderBottom: "1px solid var(--border-2)", opacity: muted ? 0.8 : 1 }}
          >
            <span className="mono" style={{ fontSize: 9, color: "var(--muted)", width: 110, flex: "none", overflow: "hidden", textOverflow: "ellipsis" }}>
              {t.connection_label}
            </span>
            <span style={{ fontWeight: 600, width: 150, flex: "none", overflow: "hidden", textOverflow: "ellipsis" }}>{t.repo_id}</span>
            <span style={{ flex: 1 }}>
              {targetLine(t)}
              {t.detail && <span style={{ color: "var(--muted)" }}> — {t.detail}</span>}
            </span>
            {t.pr_url && (
              <a href={t.pr_url} target="_blank" rel="noreferrer" style={{ color: "inherit", fontSize: 11 }}>
                PR
              </a>
            )}
            {!t.pr_url && t.deep_link_url && (
              <a href={t.deep_link_url} target="_blank" rel="noreferrer" style={{ color: "inherit", fontSize: 11 }}>
                Open
              </a>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Btn({ children, onClick, disabled, primary }: { children: React.ReactNode; onClick: () => void; disabled?: boolean; primary?: boolean }) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      style={{
        fontSize: 12, fontWeight: 600, padding: "7px 13px", borderRadius: 6,
        border: primary ? "1px solid var(--fg)" : "1px solid var(--border)",
        background: primary ? "var(--fg)" : "transparent",
        color: primary ? "var(--bg)" : "var(--fg-2)",
        cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.5 : 1,
      }}
    >
      {children}
    </button>
  );
}
