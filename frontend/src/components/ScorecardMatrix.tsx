/* Hygiene scorecard matrix (prototype): sticky repo column, grouped check columns,
   per-cell status glyph; failing-only dims passing cells to 0.12 opacity. */

import { useState } from "react";
import { Link } from "react-router-dom";
import { type Scorecard } from "../lib/api";
import { formatPct, hygColor, scoreExplanation, viz, type FindingStatus } from "../lib/status";
import { BulkRemediation } from "./BulkRemediation";

const CELL = 42;
const REPO_COL = 230;

interface BulkPrompt {
  checkId: string;
  label: string;
}

/** `scope` is the active connection ("all" = every connection): a bulk plan covers exactly it. */
export function ScorecardMatrix({ data, failingOnly, scope = "all" }: { data: Scorecard; failingOnly: boolean; scope?: string }) {
  const [prompt, setPrompt] = useState<BulkPrompt | null>(null);
  const checks = data.checks ?? [];
  const groups = data.groups ?? [];
  const rows = data.rows ?? [];

  return (
    <>
    <div
      className="hg-scroll-x"
      role="region"
      aria-label="Scorecard matrix"
      tabIndex={0}
      style={{ border: "1px solid var(--border)", borderRadius: 8, overflow: "auto", background: "var(--surface)" }}
    >
      <div style={{ minWidth: "max-content" }}>
        {/* group header */}
        <div style={{ display: "flex", borderBottom: "1px solid var(--border)", background: "var(--surface-2)" }}>
          <div style={stickyHead}>Repository</div>
          {groups.map((g) => (
            <div
              key={g.label}
              style={{
                flex: "none",
                width: (g.span ?? 1) * CELL,
                padding: "7px 10px",
                fontSize: 10,
                fontWeight: 600,
                textTransform: "uppercase",
                letterSpacing: "0.05em",
                color: "var(--muted)",
                borderRight: "1px solid var(--border)",
              }}
            >
              {g.label}
            </div>
          ))}
        </div>

        {/* check labels / fail counts */}
        <div style={{ display: "flex", borderBottom: "1px solid var(--border)" }}>
          <div style={{ ...stickyCell, padding: "8px 16px", fontSize: 10, color: "var(--muted)" }}>
            {data.repo_count} repos · {checks.length} checks
          </div>
          {checks.map((c) => {
            const fails = c.fail_count ?? 0;
            // Repos the check does not apply to (spec 018) are named, never counted as fails.
            const na = c.not_applicable_count ?? 0;
            const naNote = na ? ` · ${na} not applicable` : "";
            const actionable = fails > 0 && !!c.id;
            const count = (
              <span className="mono" style={{ fontSize: 9, fontWeight: 700, color: fails ? "var(--fail)" : "var(--muted)" }}>
                {fails || "·"}
              </span>
            );
            const cellStyle = {
              flex: "none", width: CELL, padding: "6px 0", textAlign: "center" as const,
              borderRight: "1px solid var(--border-2)",
            };
            // A fail count is a button (keyboard-operable) only when it can start a bulk plan.
            return actionable ? (
              <button
                type="button"
                key={c.id}
                onClick={() => setPrompt({ checkId: c.id as string, label: c.label ?? (c.id as string) })}
                title={`Plan a bulk fix for "${c.label}" (${fails} failing${naNote})`}
                aria-label={`Plan a bulk fix for ${c.label}: ${fails} failing`}
                style={{ ...cellStyle, cursor: "pointer", background: "transparent", border: "none", borderRight: cellStyle.borderRight, font: "inherit" }}
              >
                {count}
              </button>
            ) : (
              <div key={c.id} style={cellStyle} title={`${c.label}${naNote}`}>
                <span aria-hidden="true">{count}</span>
                <span className="sr-only">{c.label}: {fails} failing{naNote}</span>
              </div>
            );
          })}
        </div>

        {/* rows */}
        {rows.map((row) => (
          // Connection-scoped key: same-named repos on two connections are two rows (Principle I).
          <div key={`${row.connection_id}/${row.repo_id}`} style={{ display: "flex", borderBottom: "1px solid var(--border-2)" }}>
            <Link
              to={`/repos/${row.connection_id}/${row.repo_id}`}
              style={{ ...stickyCell, padding: "9px 16px", cursor: "pointer", display: "flex", alignItems: "center", gap: 8, color: "inherit", textDecoration: "none" }}
            >
              <span
                className="mono"
                style={{ fontSize: 11, fontWeight: 700, color: hygColor(row.hygiene_pct), width: 30 }}
                title={scoreExplanation(row.score)}
              >
                {formatPct(row.hygiene_pct)}
              </span>
              <span style={{ fontWeight: 600, fontSize: 12, flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {row.repo_id}
              </span>
              <span
                className="mono"
                style={{ fontSize: 8, color: "var(--muted)", border: "1px solid var(--border)", borderRadius: 3, padding: "1px 4px" }}
              >
                {row.connection_badge}
              </span>
            </Link>
            {(row.cells ?? []).map((cell, i) => {
              const status = cell as FindingStatus;
              const v = viz(status);
              const dim = failingOnly && (status === "pass" || status === "not_applicable");
              return (
                <div
                  key={i}
                  style={{
                    flex: "none",
                    width: CELL,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    borderRight: "1px solid var(--border-2)",
                    fontSize: 12,
                    color: v.color,
                    opacity: dim ? 0.12 : 1,
                  }}
                  title={`${checks[i]?.label}: ${v.label}`}
                >
                  <span aria-hidden="true">{v.glyph}</span>
                  <span className="sr-only">
                    {checks[i]?.label}: {v.label}
                  </span>
                </div>
              );
            })}
          </div>
        ))}
      </div>
    </div>
    {prompt && (
      <BulkRemediation
        checkId={prompt.checkId}
        label={prompt.label}
        connectionIds={scope === "all" ? null : [scope]}
        onClose={() => setPrompt(null)}
      />
    )}
    </>
  );
}

const stickyHead: React.CSSProperties = {
  flex: "none",
  width: REPO_COL,
  padding: "7px 16px",
  fontSize: 10,
  fontWeight: 600,
  textTransform: "uppercase",
  letterSpacing: "0.05em",
  color: "var(--muted)",
  position: "sticky",
  left: 0,
  background: "var(--surface-2)",
  zIndex: 2,
  borderRight: "1px solid var(--border)",
};

const stickyCell: React.CSSProperties = {
  flex: "none",
  width: REPO_COL,
  position: "sticky",
  left: 0,
  background: "var(--surface)",
  zIndex: 1,
  borderRight: "1px solid var(--border)",
};
