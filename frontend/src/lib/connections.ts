/* Connection display helpers (spec 013). Everything here reads structured contract fields
   (selection, unavailable_capabilities, connection_path, connect_status) — never a display
   string — and keeps the wording in one place for the Providers screen and its dialogs. */

import type { ConnectionCard, ConnectionPath } from "./api";
import { REASON_LABEL } from "./freshness";

export const CAPABILITY_LABEL: Record<string, string> = {
  open_pull_request: "Open fix PRs",
  write_settings: "Settings fixes",
};

export const SELECTION_LABEL: Record<string, string> = {
  all: "all",
  subset: "selected",
  none: "none",
};

/** The toast for a return from the GitHub App flow, or null when the URL carries none. */
export function connectNotice(params: URLSearchParams): { text: string; tone?: "error" } | null {
  const status = params.get("connect_status");
  const error = params.get("connect_error");
  if (error) {
    const reason: Record<string, string> = {
      installation_incomplete: "the installation did not complete — run Connect with GitHub again",
      installation_lookup_failed: "Hangar could not read the installation from GitHub",
      conversion_failed: "GitHub did not hand back the new App",
      no_registration: "no App is registered for that host — start again",
      invalid_host: "that is not a GitHub host — enter an https:// URL such as https://github.com",
      cannot_store: "Hangar has no usable HANGAR_SECRET_KEY, so it could not store the App's key — set one and restart; nothing was created on GitHub",
    };
    return { text: `Couldn’t connect to GitHub (${reason[error] ?? error.replace(/_/g, " ")})`, tone: "error" };
  }
  if (status === "approval_pending") {
    return { text: "Installation requested — waiting for an organization owner to approve it on GitHub. Nothing was created." };
  }
  if (status === "selection_updated") {
    return { text: "Repository access changed on GitHub — refreshing that connection" };
  }
  if (status === "reconnected") return { text: "Reconnected · fetching repos…" };
  if (params.get("connected")) return { text: "Connected · fetching repos…" };
  return null;
}

/** The advertised path a card was made through, from the served qualification table. */
export function pathOf(card: ConnectionCard, paths: ConnectionPath[] | undefined): ConnectionPath | undefined {
  return (paths ?? []).find((p) => p.id === card.connection_path);
}

/** The path a NEW connection would take, from the add dialog's choices. */
export function pathForForm(
  providerType: "github" | "gitea",
  host: string,
  method: "one-click" | "pat" | "reuse" | "app",
): string {
  if (providerType === "gitea") return "gitea-1.24";
  let hostname: string;
  try {
    hostname = new URL(host.trim() || "https://github.com").hostname;
  } catch {
    hostname = host.trim();
  }
  if (hostname !== "github.com" && hostname !== "www.github.com") {
    return hostname.endsWith(".ghe.com") ? "github-ghec-dr" : "github-ghes";
  }
  if (method === "one-click") return "github-app";
  if (method === "app") return "github-byo-app";
  return "github-pat";
}

/** The provider refused this connection's stored credential (#210). Read from the connection's
 *  own credential state, not the last sync attempt: replacing the credential clears the state at
 *  once, while the last attempt keeps describing the old credential until the next sync. */
export function credentialRejected(card: ConnectionCard): boolean {
  return card.credential_status === "rejected";
}

/* ---- Connection health: what a connection's status dot means (owner report, 0.5.1) ----
   One encoding for every place that draws a connection's dot (topbar switcher, Providers
   card), read from the card's structured state — credential, last attempt, freshness — never
   from write access. Write access is a separate fact with its own words ("read-only"), so a
   colour never stands for two things (Constitution VIII). */

export type HealthTone = "pass" | "warn" | "fail" | "unknown";

export interface ConnectionHealth {
  tone: HealthTone;
  /** Short visible label ("synced", "last sync failed", …). */
  label: string;
  /** One sentence for the tooltip: what the colour rests on. */
  detail: string;
}

export const HEALTH_COLOR: Record<HealthTone, string> = {
  pass: "var(--pass)",
  warn: "var(--warn)",
  fail: "var(--fail)",
  unknown: "var(--unknown)",
};

/** The legend, in severity order: every colour a connection dot can take, and what it means. */
export const HEALTH_LEGEND: { tone: HealthTone; text: string }[] = [
  { tone: "pass", text: "synced and fresh" },
  { tone: "warn", text: "stale or partly synced" },
  { tone: "fail", text: "sync failing or credential refused" },
  { tone: "unknown", text: "not synced yet, or demo data" },
];

const SEVERITY: Record<HealthTone, number> = { pass: 0, unknown: 1, warn: 2, fail: 3 };


export function pluralRepos(n: number): string {
  return `${n} repo${n === 1 ? "" : "s"}`;
}

/** The health of one connection, first match wins: demo → credential → never synced → last
    attempt failed / partial → stale (`degraded`) → synced. */
export function connectionHealth(c: ConnectionCard): ConnectionHealth {
  if (c.demo) {
    return { tone: "unknown", label: "demo", detail: "Sample data from the offline simulator — not read from a provider" };
  }
  if (c.credential_status === "rejected") {
    return {
      tone: "fail",
      label: "credential rejected",
      detail: "The provider refused this connection's credential (expired, revoked or uninstalled) — reconnect or replace it on Providers",
    };
  }
  if (c.credential_status === "missing" || c.credential_status === "unreadable") {
    return {
      tone: "fail",
      label: c.credential_status === "missing" ? "no credential" : "credential unreadable",
      detail: "Hangar holds no usable credential for this connection, so it cannot sync",
    };
  }
  const attempt = c.last_attempt;
  if (!attempt) {
    return { tone: "unknown", label: "not synced yet", detail: "No sync has run for this connection yet" };
  }
  const why = attempt.reason ? ` (${REASON_LABEL[attempt.reason] ?? attempt.reason})` : "";
  if (attempt.outcome === "failed") {
    return { tone: "fail", label: "last sync failed", detail: `The last sync failed${why}; scores show the last good snapshot` };
  }
  if (attempt.outcome === "partial") {
    return { tone: "warn", label: "last sync partial", detail: `The last sync was partial${why}; some repos show an older snapshot` };
  }
  if (c.degraded) {
    return {
      tone: "warn",
      label: "stale",
      detail: "The last successful sync is older than the stale threshold, or some repos are not fresh",
    };
  }
  return { tone: "pass", label: "synced", detail: "The last sync succeeded and every repo's snapshot is fresh" };
}

/** "All connections": null when there are none (nothing to claim); otherwise the worst
    constituent's tone — green only when every connection is live and synced. */
export function fleetHealth(cards: ConnectionCard[]): ConnectionHealth | null {
  if (cards.length === 0) return null;
  const each = cards.map((c) => ({ c, h: connectionHealth(c) }));
  const worst = each.reduce((a, b) => (SEVERITY[b.h.tone] > SEVERITY[a.h.tone] ? b : a));
  const notOk = each.filter((e) => e.h.tone !== "pass");
  if (notOk.length === 0) {
    const n = cards.length;
    return {
      tone: "pass",
      label: n === 1 ? "synced" : `all ${n} synced`,
      detail: n === 1 ? "The connection's last sync succeeded and is fresh" : `All ${n} connections' last syncs succeeded and are fresh`,
    };
  }
  return {
    tone: worst.h.tone,
    label: `${notOk.length} of ${cards.length} ${worst.h.tone === "unknown" ? "not live-synced" : "need attention"}`,
    detail: notOk.map((e) => `${e.c.label ?? e.c.id}: ${e.h.label}`).join(" · "),
  };
}

/** Whether to say "read-only": a live connection that cannot open fix PRs or change settings. */
export function isReadOnly(c: ConnectionCard): boolean {
  return !c.demo && !c.writes;
}

export const READ_ONLY_TEXT =
  "Read-only — Hangar can read and score these repos but cannot open fix PRs or change settings. Grant write access to enable fixes.";
export const READ_ONLY_DOC = "docs/connecting.md#writable-connections";
