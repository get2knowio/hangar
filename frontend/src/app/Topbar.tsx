/* Topbar (52px): brand lockup + breadcrumb, connection switcher, synced indicator, theme toggle.
   The bar is Deep ink in both themes; .hg-topbar re-scopes the colour tokens for it (tokens.css). */

import { Link, useLocation } from "react-router-dom";
import { ConnSwitcher } from "../components/ConnSwitcher";
import { useOverview, useSyncFleet } from "../lib/api";
import { refreshMessage } from "../lib/freshness";
import { useConnection, useTheme, useToast } from "./state";

const TITLES: Record<string, string> = {
  "/": "Fleet overview",
  "/scorecard": "Hygiene scorecard",
  "/catalog": "Catalog & policy",
  "/providers": "Providers & access",
};

function titleFor(path: string): string {
  if (path.startsWith("/repos/")) return "Repository";
  return TITLES[path] ?? "Fleet overview";
}

export function Topbar() {
  const { pathname } = useLocation();
  const { theme, toggle } = useTheme();
  const { active } = useConnection();
  const { show } = useToast();
  const syncFleet = useSyncFleet();

  // Honest, single-sourced staleness: /fleet/overview computes summary.synced as the OLDEST
  // successful sync across the scoped connections ("never" if any has none), so one fresh
  // connection can never hide a stale one (spec 006) — no hardcoded value. Reuses the query
  // the Sidebar already loads, so it costs nothing extra.
  const overview = useOverview(active);
  const synced = overview.data?.summary?.synced ?? "—";
  const degraded = overview.data?.summary?.freshness?.degraded_connections ?? 0;

  return (
    <header
      className="hg-topbar"
      style={{
        flex: "none",
        minHeight: 52,
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        padding: "0 18px",
        borderBottom: "1px solid var(--border)",
        background: "var(--surface)",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
        <Link
          to="/"
          aria-label="Hangar — fleet overview"
          title="Fleet overview"
          style={{ display: "flex", alignItems: "center", gap: 9, textDecoration: "none", color: "inherit" }}
        >
          {/* The brand lockup: monogram + wordmark (docs/brand/) on the Deep-ink bar, so the
              wordmark is its ivory cut in both themes. Both images are decorative — the link's
              aria-label carries the accessible name "Hangar". */}
          <img src="/brand/hangar-mark.svg" alt="" width={24} height={24} style={{ display: "block" }} />
          <img src="/brand/wordmark-ivory.png" alt="" style={{ display: "block", height: 17, width: "auto" }} />
        </Link>
        <span style={{ color: "var(--border)" }}>/</span>
        <span style={{ fontSize: 13, color: "var(--fg-2)", fontWeight: 500 }}>{titleFor(pathname)}</span>
      </div>

      <div className="hg-topbar-tools" style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <ConnSwitcher />
        <span style={{ fontSize: 11, color: "var(--muted)" }}>synced {synced}</span>
        {degraded > 0 && (
          <span
            role="status"
            title="Connections whose last success is stale or missing, or whose last sync attempt did not fully succeed — cached data is shown"
            style={{
              fontSize: 10,
              fontWeight: 700,
              color: "var(--warn)",
              background: "var(--warn-bg)",
              borderRadius: 5,
              padding: "2px 8px",
            }}
          >
            {degraded} stale
          </span>
        )}
        <button
          onClick={() =>
            syncFleet.mutate(undefined, {
              onSuccess: (result) => {
                const m = refreshMessage(result);
                show(m.text, m.tone);
              },
              onError: () => show("Fleet refresh failed", "error"),
            })
          }
          disabled={syncFleet.isPending}
          title="Re-interrogate every connection now"
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            padding: "6px 10px",
            border: "1px solid var(--border)",
            borderRadius: 6,
            cursor: syncFleet.isPending ? "default" : "pointer",
            fontSize: 11,
            fontWeight: 600,
            color: "var(--fg-2)",
            background: "transparent",
            fontFamily: "inherit",
            opacity: syncFleet.isPending ? 0.6 : 1,
          }}
        >
          <span
            aria-hidden="true"
            style={{
              display: "inline-block",
              animation: syncFleet.isPending ? "hgspin .8s linear infinite" : undefined,
            }}
          >
            ↻
          </span>
          {syncFleet.isPending ? "Refreshing…" : "Refresh"}
        </button>
        <button
          onClick={toggle}
          aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            padding: "6px 10px",
            border: "1px solid var(--border)",
            borderRadius: 6,
            cursor: "pointer",
            fontSize: 11,
            fontWeight: 600,
            color: "var(--fg-2)",
            background: "transparent",
            fontFamily: "inherit",
          }}
        >
          {theme === "dark" ? "☀ Light" : "☾ Dark"}
        </button>
      </div>
    </header>
  );
}
