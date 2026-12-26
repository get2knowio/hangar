/* Accepting preview checks into the score (issue #263). A check added to the catalog after the
   policy was last reviewed is "preview": evaluated and shown, but in neither the numerator nor
   the denominator until an operator accepts it — fleet-wide (install scope) or for one repo
   (repo scope). Every accept opens on its impact preview, a dry run that changes nothing; only
   the operator's confirm applies it (Constitution II). Withdrawing a per-repo acceptance goes
   through the same preview → confirm. */

import { useEffect, useState } from "react";
import { Modal } from "./Modal";
import { useToast } from "../app/state";
import {
  type AcceptanceImpact,
  type AcceptanceRequest,
  type ScoreSetEvent,
  type WithdrawRequest,
  useAcceptance,
  useAcceptancePreview,
  useSyncConnection,
  useSyncFleet,
} from "../lib/api";
import { refreshMessage } from "../lib/freshness";
import { formatPct } from "../lib/status";

export type AcceptancePlan =
  | { withdraw?: false; body: AcceptanceRequest }
  | { withdraw: true; body: WithdrawRequest };

const btn = {
  padding: "6px 12px",
  borderRadius: 6,
  fontSize: 12,
  fontWeight: 600,
  cursor: "pointer",
  fontFamily: "inherit",
} as const;

/** Small "Preview · not scored" chip shown wherever a preview check appears. */
export function PreviewChip({ label = "Preview · not scored" }: { label?: string }) {
  return (
    <span
      data-testid="preview-chip"
      style={{
        fontSize: 9,
        fontWeight: 700,
        color: "var(--warn)",
        background: "var(--warn-bg)",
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

type RepoImpact = AcceptanceImpact["repos"][number];
type NoChangeReason = NonNullable<RepoImpact["no_change_reason"]>;

function repos(n: number): string {
  return `${n} repo${n === 1 ? "" : "s"}`;
}

function names(rows: RepoImpact[]): string {
  const shown = rows.slice(0, 3).map((r) => r.repo_id);
  return rows.length > shown.length ? `${shown.join(", ")} and ${rows.length - shown.length} more` : shown.join(", ");
}

/** Why each affected repo whose figure stays put stays put — read from the structured
    `no_change_reason`, so "no score changes" is never an unexplained no-op (Constitution VIII). */
const NO_CHANGE_TEXT: Record<NoChangeReason, (rows: RepoImpact[], withdraw: boolean) => string> = {
  awaiting_sync: (rows, withdraw) =>
    `${repos(rows.length)} (${names(rows)}) ${rows.length === 1 ? "has" : "have"} no score yet: ` +
    `${rows.length === 1 ? "its" : "their"} last snapshot was taken before this version of Hangar recorded ` +
    `what it checks, so these checks have not been evaluated there. The score, ` +
    `${withdraw ? "without" : "with"} them in it, appears after the next sync.`,
  not_measured: (rows) =>
    `${repos(rows.length)} (${names(rows)}) ${rows.length === 1 ? "has" : "have"} no score before or after, ` +
    `for a reason unrelated to these checks.`,
  not_counted: (rows) =>
    `${repos(rows.length)} (${names(rows)}): the checks do not apply or are suppressed, so the score stays the same.`,
  same_figure: (rows, withdraw) =>
    `${repos(rows.length)} (${names(rows)}) ${withdraw ? "stop scoring" : "now score"} these checks, ` +
    `but the percentage rounds to the same value.`,
};

const NO_CHANGE_ORDER: NoChangeReason[] = ["awaiting_sync", "same_figure", "not_counted", "not_measured"];

/** Connections whose repos wait for a sync before the accepted checks show in their figure. */
export function awaitingConnections(impact: AcceptanceImpact): string[] {
  return [...new Set(impact.repos.filter((r) => r.no_change_reason === "awaiting_sync").map((r) => r.connection_id))];
}

function ImpactSummary({ impact, withdraw }: { impact: AcceptanceImpact; withdraw: boolean }) {
  const changed = impact.repos.filter((r) => r.score_changes);
  const shown = changed.slice(0, 8);
  const before = impact.fleet_before.compliance_pct;
  const after = impact.fleet_after.compliance_pct;
  const unchanged = NO_CHANGE_ORDER.map((reason) => ({
    reason,
    rows: impact.repos.filter((r) => !r.score_changes && r.no_change_reason === reason),
  })).filter((g) => g.rows.length > 0);
  return (
    <div data-testid="acceptance-impact" style={{ fontSize: 12, lineHeight: 1.55 }}>
      <p style={{ margin: "0 0 8px" }}>
        {withdraw ? "Withdrawing" : "Accepting"}{" "}
        <strong>{impact.checks.map((c) => c.label).join(", ")}</strong>{" "}
        {impact.scope === "repo"
          ? `for ${impact.repo_count} repo${impact.repo_count === 1 ? "" : "s"}`
          : `into the fleet-wide policy (${impact.repo_count} repo${impact.repo_count === 1 ? "" : "s"})`}
        .
      </p>
      <p data-testid="acceptance-impact-counts" style={{ margin: "0 0 8px" }}>
        {impact.changed_count === 0
          ? "No repo's score changes"
          : `${impact.changed_count} repo score${impact.changed_count === 1 ? "" : "s"} change`}
        {impact.affected_count > impact.changed_count
          ? ` (${impact.affected_count} gain or lose a scored check)`
          : ""}
        .
        {impact.scope !== "repo" && (
          <>
            {" "}
            {before == null && after == null
              ? "Fleet compliance is not measured, before or after."
              : `Fleet compliance ${formatPct(before)} → ${formatPct(after)}.`}
          </>
        )}
      </p>
      {unchanged.length > 0 && (
        <ul data-testid="acceptance-impact-unchanged" style={{ margin: "0 0 8px", paddingLeft: 16 }}>
          {unchanged.map((g) => (
            <li key={g.reason} data-testid={`unchanged-${g.reason}`} style={{ fontSize: 11.5 }}>
              {NO_CHANGE_TEXT[g.reason](g.rows, withdraw)}
            </li>
          ))}
        </ul>
      )}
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
      {impact.catalog_version_after !== impact.catalog_version_before && (
        <p style={{ margin: 0, color: "var(--muted)", fontSize: 11 }}>
          The policy moves from catalog version {impact.catalog_version_before} to {impact.catalog_version_after}.
        </p>
      )}
    </div>
  );
}

/** Preview the impact of an accept or withdrawal, then apply it on confirm. */
export function AcceptanceDialog({
  title,
  plan,
  onClose,
}: {
  title: string;
  plan: AcceptancePlan;
  onClose: () => void;
}) {
  const preview = useAcceptancePreview();
  const apply = useAcceptance();
  const syncConn = useSyncConnection();
  const syncFleet = useSyncFleet();
  const { show } = useToast();
  // Set once the change is applied and some affected repos still wait on a sync: the dialog
  // stays open to say so and offer the refresh, instead of closing on a figure that did not move.
  const [applied, setApplied] = useState<{ awaiting: number; connections: string[] } | null>(null);
  const withdraw = plan.withdraw === true;
  const planKey = JSON.stringify(plan);

  useEffect(() => {
    preview.mutate(plan);
    // The plan is fixed for the dialog's lifetime; re-run only if a different plan arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planKey]);

  const confirm = () =>
    apply.mutate(plan, {
      onSuccess: (result) => {
        const impact = result?.impact ?? preview.data;
        const connections = impact ? awaitingConnections(impact) : [];
        if (withdraw || !impact || connections.length === 0) {
          onClose();
          return;
        }
        setApplied({ awaiting: impact.awaiting_sync_count, connections });
      },
    });

  const refreshing = syncConn.isPending || syncFleet.isPending;
  const refresh = () => {
    if (!applied) return;
    const done = {
      onSuccess: (r: Parameters<typeof refreshMessage>[0]) => {
        const m = refreshMessage(r);
        show(m.text, m.tone);
        onClose();
      },
      onError: () => show("Refresh failed — use Refresh on the Providers screen", "error"),
    };
    if (applied.connections.length === 1) syncConn.mutate(applied.connections[0], done);
    else syncFleet.mutate(undefined, done);
  };

  if (applied) {
    return (
      <Modal onClose={onClose} label={title} width={520}>
        <h2 style={{ margin: "0 0 10px", fontSize: 16, fontWeight: 700 }}>{title}</h2>
        <p data-testid="acceptance-awaiting-sync" role="status" style={{ fontSize: 12, lineHeight: 1.55, margin: 0 }}>
          Accepted. {repos(applied.awaiting)} {applied.awaiting === 1 ? "has" : "have"} no score until{" "}
          {applied.awaiting === 1 ? "its" : "their"} next sync, because these checks have not been evaluated there
          yet; the dashboard shows the new score once that sync lands. Refresh now, or wait for the scheduled
          poll.
        </p>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 16 }}>
          <button
            type="button"
            onClick={onClose}
            style={{ ...btn, background: "transparent", color: "var(--fg-2)", border: "1px solid var(--border)" }}
          >
            Done
          </button>
          <button
            type="button"
            onClick={refresh}
            disabled={refreshing}
            style={{
              ...btn,
              background: "var(--fg)",
              color: "var(--surface)",
              border: "1px solid var(--fg)",
              opacity: refreshing ? 0.5 : 1,
            }}
          >
            {refreshing ? "Refreshing…" : "Refresh now"}
          </button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal onClose={onClose} label={title} width={520}>
      <h2 style={{ margin: "0 0 10px", fontSize: 16, fontWeight: 700 }}>{title}</h2>
      {preview.isPending && (
        <div role="status" style={{ fontSize: 12, color: "var(--muted)" }}>
          Working out which scores would change…
        </div>
      )}
      {preview.isError && (
        <div role="alert" style={{ fontSize: 12, color: "var(--fail)" }}>
          Couldn't preview this change: {(preview.error as Error).message}
        </div>
      )}
      {preview.data && <ImpactSummary impact={preview.data} withdraw={withdraw} />}
      {apply.isError && (
        <div role="alert" style={{ fontSize: 12, color: "var(--fail)", marginTop: 8 }}>
          {(apply.error as Error).message}
        </div>
      )}
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 16 }}>
        <button
          type="button"
          onClick={onClose}
          style={{ ...btn, background: "transparent", color: "var(--fg-2)", border: "1px solid var(--border)" }}
        >
          Cancel
        </button>
        <button
          type="button"
          onClick={confirm}
          disabled={!preview.data || apply.isPending}
          style={{
            ...btn,
            background: "var(--fg)",
            color: "var(--surface)",
            border: "1px solid var(--fg)",
            opacity: !preview.data || apply.isPending ? 0.5 : 1,
          }}
        >
          {withdraw ? "Withdraw" : "Accept into score"}
        </button>
      </div>
    </Modal>
  );
}

/** Score-history annotations: every change to a scored check set ("+1 check (readme_badges)"). */
export function ScoreHistory({
  events,
  empty,
  repoContext = false,
}: {
  events: ScoreSetEvent[];
  empty: string;
  repoContext?: boolean;
}) {
  if (events.length === 0) {
    return <div style={{ fontSize: 12, color: "var(--muted)" }}>{empty}</div>;
  }
  return (
    <ul data-testid="score-history" style={{ margin: 0, padding: 0, listStyle: "none" }}>
      {events.map((e) => (
        <li
          key={e.id}
          style={{ display: "flex", gap: 10, alignItems: "baseline", fontSize: 12, padding: "5px 0", borderBottom: "1px solid var(--border-2)" }}
        >
          <span className="mono" style={{ fontWeight: 600 }}>
            {e.annotation}
          </span>
          <span style={{ color: "var(--muted)", fontSize: 11 }}>
            {e.scope === "repo"
              ? repoContext
                ? "this repo"
                : (e.repo_id ?? "one repo")
              : e.scope === "install"
                ? "fleet-wide"
                : `policy ${e.policy_id ?? ""}`}{" "}
            ·{" "}
            {e.actor} · {new Date(e.timestamp).toLocaleString()}
          </span>
        </li>
      ))}
    </ul>
  );
}

export { btn as acceptanceButtonStyle };
