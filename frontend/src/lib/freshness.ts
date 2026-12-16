/* Freshness helpers (spec 006): how a refresh ended, and the three separate facts a
   connection card shows — last attempt, last success, coverage. Pure functions over the
   generated contract types; no display string is ever parsed back (Constitution VII). */

import type { components } from "./api-types";

export type SyncAttempt = components["schemas"]["SyncAttempt"];
export type SyncOutcome = components["schemas"]["SyncOutcome"];
export type SyncReason = components["schemas"]["SyncReason"];
export type Coverage = components["schemas"]["Coverage"];
export type RepoFreshness = components["schemas"]["RepoFreshness"];
export type FleetFreshness = components["schemas"]["FleetFreshness"];

/** The fields of a connection card the refresh logic reads. */
export interface RefreshCard {
  id?: string;
  label?: string;
  demo?: boolean;
  last_attempt_at?: string | null;
  last_attempt?: SyncAttempt | null;
}

export const OUTCOME_LABEL: Record<SyncOutcome, string> = {
  ok: "ok",
  partial: "partial",
  failed: "failed",
};

export const REASON_LABEL: Record<SyncReason, string> = {
  provider_error: "provider error",
  rate_limited: "rate limited",
  credential_unavailable: "credential unavailable",
  credential_rejected: "credential rejected by the provider",
  listing_incomplete: "listing incomplete",
  repo_errors: "some repos failed",
};

/** An attempt "landed" when its timestamp exists and is newer than the one captured before
    the trigger (ISO-8601 UTC strings sort chronologically). */
export function attemptLanded(before: string | null | undefined, after: string | null | undefined): boolean {
  return !!after && (!before || after > before);
}

/** What a manual refresh observed, per live connection. Demo fixtures are never synced
    (nothing is observed from a provider), so they are not waited on or counted. */
export interface RefreshResult {
  live: number;
  ok: number;
  notOk: string[]; // labels of connections whose attempt landed partial or failed
  pending: string[]; // labels of connections whose attempt had not landed by the cap
}

export function summarizeRefresh(
  before: Map<string, string | null>,
  cards: RefreshCard[],
  only?: string,
): RefreshResult {
  const live = cards.filter((c) => !c.demo && (only === undefined || c.id === only) && before.has(c.id ?? ""));
  const result: RefreshResult = { live: live.length, ok: 0, notOk: [], pending: [] };
  for (const c of live) {
    const label = c.label ?? c.id ?? "";
    if (!attemptLanded(before.get(c.id ?? ""), c.last_attempt_at)) result.pending.push(label);
    else if (c.last_attempt?.outcome === "ok") result.ok += 1;
    else result.notOk.push(label);
  }
  return result;
}

/** Every live connection we are waiting on has a new attempt recorded. */
export function refreshSettled(before: Map<string, string | null>, cards: RefreshCard[], only?: string): boolean {
  return summarizeRefresh(before, cards, only).pending.length === 0;
}

/** One honest toast for a refresh: success only when every live attempt ended `ok`. */
export function refreshMessage(r: RefreshResult, subject = "Fleet"): { text: string; tone?: "error" } {
  if (r.live === 0) return { text: `${subject}: demo data only — nothing to refresh from a provider` };
  if (r.notOk.length === 0 && r.pending.length === 0) return { text: `${subject} refreshed` };
  const parts: string[] = [];
  if (r.notOk.length) parts.push(`${r.notOk.length} partial or failed (${r.notOk.join(", ")})`);
  if (r.pending.length) parts.push(`${r.pending.length} still running or backing off (${r.pending.join(", ")})`);
  return { text: `${subject} refresh: ${r.ok}/${r.live} ok · ${parts.join(" · ")}`, tone: "error" };
}

/** "ok", "partial · rate limited", … for the card's Last attempt fact. */
export function describeAttempt(a: SyncAttempt | null | undefined): string {
  if (!a) return "never";
  const reason = a.reason ? ` · ${REASON_LABEL[a.reason] ?? a.reason}` : "";
  return `${OUTCOME_LABEL[a.outcome] ?? a.outcome}${reason}`;
}

export function attemptTone(a: SyncAttempt | null | undefined): string {
  if (!a) return "var(--muted)";
  if (a.outcome === "ok") return "var(--pass)";
  if (a.outcome === "partial") return "var(--warn)";
  return "var(--fail)";
}

/** "480/500 fresh · 15 stale · 5 failing" — zero buckets are left out. */
export function describeCoverage(c: Coverage | null | undefined): string {
  if (!c) return "—";
  const extra: string[] = [];
  if (c.stale) extra.push(`${c.stale} stale`);
  if (c.failing) extra.push(`${c.failing} failing`);
  if (c.never_observed) extra.push(`${c.never_observed} never observed`);
  return [`${c.fresh}/${c.repos} fresh`, ...extra].join(" · ");
}

/** Relative time from an ISO string, for the card facts ("never" when null). */
export function ago(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "never";
  const t = Date.parse(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(t)) return "—";
  const s = Math.max(0, Math.round((now.getTime() - t) / 1000));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** A repo row's marker: null when fresh. */
export function repoMarker(f: RepoFreshness | null | undefined): { label: string; color: string; title: string } | null {
  if (!f) return null;
  if (f.sync_error) {
    const why = f.sync_error === "inaccessible" ? "not readable" : f.sync_error === "rate_limited" ? "rate limited" : "error";
    return { label: "failing", color: "var(--fail)", title: `Last read failed (${why}); showing the last good snapshot` };
  }
  if (!f.last_observed_at) return { label: "never observed", color: "var(--unknown)", title: "Not observed from the provider yet" };
  if (f.stale) return { label: "stale", color: "var(--warn)", title: "Snapshot older than the stale threshold" };
  return null;
}
