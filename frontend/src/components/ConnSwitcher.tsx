/* Topbar connection switcher: All vs per-connection, re-scopes every screen via the shared
   connection filter.

   The dot is the connection's HEALTH (lib/connections.ts `connectionHealth`: synced / stale or
   partial / failing / not synced or demo), the same encoding the Providers card uses, with its
   label shown and a legend in the menu. Write access is a separate fact, said in words
   ("read-only", with what it means and a link to the guide), never by a colour. "All
   connections" claims nothing when there are none (no dot) and otherwise takes the worst
   constituent's colour, so green means every connection is live and synced (Constitution VIII). */

import { useCallback, useRef, useState } from "react";
import { useConnection } from "../app/state";
import { docsUrl, useProviders } from "../lib/api";
import {
  HEALTH_COLOR,
  HEALTH_LEGEND,
  type ConnectionHealth,
  connectionHealth,
  fleetHealth,
  isReadOnly,
  pluralRepos,
  READ_ONLY_DOC,
  READ_ONLY_TEXT,
} from "../lib/connections";
import { useDismiss } from "../lib/useDismiss";

function Dot({ health, testId }: { health: ConnectionHealth | null; testId?: string }) {
  if (!health) return null;
  return (
    <span
      data-testid={testId}
      data-tone={health.tone}
      aria-hidden="true"
      style={{ width: 7, height: 7, borderRadius: "50%", background: HEALTH_COLOR[health.tone], flex: "none" }}
    />
  );
}

interface Option {
  id: string;
  label: string;
  meta: string;
  health: ConnectionHealth | null;
  readOnly: boolean;
}

export function ConnSwitcher() {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(rootRef, open, close);
  const { active, setActive } = useConnection();
  const { data } = useProviders();
  const connections = data?.connections ?? [];
  const totalRepos = connections.reduce((a, c) => a + (c.repos ?? 0), 0);

  const activeConn = connections.find((c) => c.id === active);
  const label = active === "all" ? "All connections" : (activeConn?.label ?? active);

  const options: Option[] = [
    {
      id: "all",
      label: "All connections",
      meta: connections.length === 0 ? "no connections" : pluralRepos(totalRepos),
      health: fleetHealth(connections),
      readOnly: false,
    },
    ...connections.map((c) => ({
      id: c.id ?? "",
      label: c.label ?? c.id ?? "",
      meta: pluralRepos(c.repos ?? 0),
      health: connectionHealth(c),
      readOnly: isReadOnly(c),
    })),
  ];
  const currentHealth = options.find((o) => o.id === active)?.health ?? null;
  const anyReadOnly = options.some((o) => o.readOnly);

  return (
    <div ref={rootRef} style={{ position: "relative" }}>
      <div
        data-testid="conn-switcher"
        onClick={() => setOpen((o) => !o)}
        title={currentHealth ? `${label}: ${currentHealth.detail}` : `${label}: no connections yet`}
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "5px 10px",
          border: "1px solid var(--border)",
          borderRadius: 6,
          cursor: "pointer",
          background: "var(--surface)",
        }}
      >
        <Dot health={currentHealth} testId="conn-switcher-dot" />
        <span className="mono" style={{ fontSize: 11, fontWeight: 600, color: "var(--fg)" }}>
          {label}
        </span>
        <span style={{ color: "var(--muted)", fontSize: 10 }}>▾</span>
      </div>
      {open && (
        <div
          data-testid="conn-switcher-menu"
          style={{
            position: "absolute",
            top: 38,
            right: 0,
            width: 300,
            background: "var(--surface)",
            border: "1px solid var(--border)",
            borderRadius: 8,
            boxShadow: "0 8px 28px rgba(0,0,0,.14)",
            padding: 5,
            zIndex: 50,
            animation: "hgfade .12s ease",
          }}
        >
          {options.map((opt) => (
            <div
              key={opt.id}
              data-testid={`conn-option-${opt.id}`}
              onClick={() => {
                setActive(opt.id);
                setOpen(false);
              }}
              title={opt.health?.detail}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 9,
                padding: "8px 9px",
                borderRadius: 5,
                cursor: "pointer",
              }}
            >
              <span style={{ width: 13, textAlign: "center", color: "var(--pass)", fontSize: 11 }}>
                {active === opt.id ? "✓" : ""}
              </span>
              {opt.health ? <Dot health={opt.health} /> : <span style={{ width: 7, flex: "none" }} />}
              <span style={{ flex: 1, minWidth: 0 }}>
                <span className="mono" style={{ display: "block", fontSize: 11.5, fontWeight: 600 }}>
                  {opt.label}
                </span>
                {opt.health && (
                  <span data-testid={`conn-status-${opt.id}`} style={{ display: "block", fontSize: 10, color: "var(--muted)" }}>
                    {opt.health.label}
                    {opt.readOnly && (
                      <>
                        {" · "}
                        <span data-testid={`read-only-${opt.id}`} title={READ_ONLY_TEXT} style={{ color: "var(--fg-2)" }}>
                          read-only
                        </span>
                      </>
                    )}
                  </span>
                )}
              </span>
              <span style={{ fontSize: 10, color: "var(--muted)" }}>{opt.meta}</span>
            </div>
          ))}
          <div
            data-testid="conn-switcher-legend"
            style={{
              borderTop: "1px solid var(--border-2)",
              margin: "4px 0 0",
              padding: "8px 9px 4px",
              fontSize: 10,
              color: "var(--muted)",
              lineHeight: 1.6,
            }}
          >
            {connections.length === 0 ? (
              <div>No connections yet — add one on Providers.</div>
            ) : (
              <>
                {HEALTH_LEGEND.map((l) => (
                  <div key={l.tone} style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span style={{ width: 6, height: 6, borderRadius: "50%", background: HEALTH_COLOR[l.tone], flex: "none" }} />
                    {l.text}
                  </div>
                ))}
                <div>All connections takes the colour of the connection that is worst off.</div>
              </>
            )}
            {anyReadOnly && (
              <div data-testid="read-only-explainer" style={{ marginTop: 4 }}>
                {READ_ONLY_TEXT}{" "}
                <a href={docsUrl(READ_ONLY_DOC)} target="_blank" rel="noreferrer" style={{ color: "inherit", fontWeight: 600 }}>
                  How to grant it
                </a>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
