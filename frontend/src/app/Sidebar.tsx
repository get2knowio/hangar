/* Sidebar (212px): FLEET nav with active highlight + live urgency badges, and the
   Access footer. Overview badge = CI-fail + critical-alert count (--fail); Scorecard
   badge = repos < 65% hygiene (--warn). (T035, T045, ui-spec §App shell) */

import { Link, useLocation } from "react-router-dom";
import { useConnection } from "./state";
import { logout, useMe, useOverview, useScorecard } from "../lib/api";

export function Sidebar() {
  const { pathname } = useLocation();
  const { active } = useConnection();
  const overview = useOverview(active);
  const scorecard = useScorecard(active, false);
  const me = useMe();

  // Urgency badge from structured summary fields (CI-fail + critical alerts), not a
  // re-parsed display string.
  const summary = overview.data?.summary;
  const overviewBadge = (summary?.ci_failing ?? 0) + (summary?.critical_alerts ?? 0);
  const scorecardBadge = (scorecard.data?.rows ?? []).filter((r) => (r.hygiene_pct ?? 100) < 65).length;

  const items = [
    { path: "/", icon: "◉", label: "Overview", badge: overviewBadge, badgeColor: "var(--fail)" },
    { path: "/scorecard", icon: "▤", label: "Scorecard", badge: scorecardBadge, badgeColor: "var(--warn)" },
    { path: "/catalog", icon: "☰", label: "Catalog & policy", badge: 0, badgeColor: "var(--warn)" },
    { path: "/providers", icon: "⇄", label: "Providers", badge: 0, badgeColor: "var(--warn)" },
  ];

  const isActive = (path: string) =>
    path === "/" ? pathname === "/" || pathname.startsWith("/repos/") : pathname === path;

  // The footer states the ACTUAL mode, never a default guessed while /me loads (Constitution
  // VIII): before the answer arrives it says nothing about access.
  const accessMode = me.data?.access_mode;
  const isOidc = accessMode === "oidc";

  return (
    <div
      className="hg-sidebar"
      style={{
        flex: "none",
        width: 212,
        borderRight: "1px solid var(--border)",
        background: "var(--surface)",
        display: "flex",
        flexDirection: "column",
        padding: "14px 10px",
      }}
    >
      <div
        id="nav-fleet-label"
        className="hg-sidebar-label"
        style={{
          fontSize: 10,
          fontWeight: 600,
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          color: "var(--muted)",
          padding: "4px 10px 8px",
        }}
      >
        Fleet
      </div>
      <nav aria-labelledby="nav-fleet-label" className="hg-nav">
      {items.map((it) => {
        const act = isActive(it.path);
        return (
          <Link
            key={it.path}
            to={it.path}
            aria-current={act ? "page" : undefined}
            className="hg-nav-item"
            style={{
              textDecoration: "none",
              display: "flex",
              alignItems: "center",
              gap: 10,
              padding: "8px 10px",
              borderRadius: 6,
              cursor: "pointer",
              marginBottom: 2,
              background: act ? "var(--hover)" : "transparent",
              // Decorative brass rule on the active item. The state itself is carried by
              // aria-current, the bold label and the background, so the rule needs no contrast.
              boxShadow: act ? "inset 2px 0 0 var(--brand-brass)" : undefined,
            }}
          >
            <span aria-hidden="true" style={{ width: 15, fontSize: 13, textAlign: "center", color: act ? "var(--fg)" : "var(--muted)" }}>
              {it.icon}
            </span>
            <span style={{ fontSize: 13, fontWeight: act ? 700 : 500, color: act ? "var(--fg)" : "var(--fg-2)", flex: 1 }}>
              {it.label}
            </span>
            {it.badge > 0 && (
              <span
                className="mono"
                style={{
                  fontSize: 10,
                  fontWeight: 600,
                  color: "var(--surface)",
                  background: it.badgeColor,
                  borderRadius: 9,
                  padding: "1px 6px",
                }}
              >
                {it.badge}
                <span className="sr-only"> need attention</span>
              </span>
            )}
          </Link>
        );
      })}
      </nav>

      <div className="hg-sidebar-footer" style={{ marginTop: "auto", padding: 10, borderTop: "1px solid var(--border-2)" }}>
        {accessMode && (
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
            <span
              aria-hidden="true"
              style={{
                width: 7,
                height: 7,
                borderRadius: "50%",
                background: accessMode === "disabled" ? "var(--warn)" : "var(--pass)",
              }}
            />
            <span style={{ fontSize: 11, fontWeight: 600, color: "var(--fg-2)" }}>Access: {accessMode}</span>
          </div>
        )}
        {!accessMode ? null : accessMode === "disabled" ? (
          <div data-testid="access-footer" className="mono" style={{ fontSize: 9.5, color: "var(--muted)", lineHeight: 1.5 }}>
            no access control
            <br />
            evaluation only
          </div>
        ) : isOidc ? (
          <>
            <div className="mono" style={{ fontSize: 9.5, color: "var(--muted)", lineHeight: 1.5 }}>
              {me.data?.actor ?? "signed in"} · OIDC
            </div>
            <button
              onClick={() => logout()}
              style={{
                marginTop: 8,
                fontSize: 11,
                fontWeight: 600,
                width: "100%",
                padding: "5px 10px",
                borderRadius: 6,
                border: "1px solid var(--border)",
                background: "transparent",
                color: "var(--fg-2)",
                cursor: "pointer",
                fontFamily: "inherit",
              }}
            >
              Sign out
            </button>
          </>
        ) : (
          <div data-testid="access-footer" className="mono" style={{ fontSize: 9.5, color: "var(--muted)", lineHeight: 1.5 }}>
            {me.data?.user_header ?? "Remote-User"} · fail-closed
            <br />
            behind the reverse proxy
          </div>
        )}
        {/* Which build is running — baked in at SPA build time (vite define). */}
        <div
          className="mono"
          style={{ fontSize: 9.5, color: "var(--muted)", marginTop: 8, opacity: 0.8 }}
        >
          Hangar v{__APP_VERSION__}
        </div>
      </div>
    </div>
  );
}
