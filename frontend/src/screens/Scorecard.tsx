/* Hygiene scorecard (/scorecard) — matrix + roll-up, top-drift chips, failing-only
   toggle (FR-005–FR-007). */

import { useState } from "react";
import { Link } from "react-router-dom";
import { BulkRuns } from "../components/BulkRuns";
import { ErrorState } from "../components/ErrorState";
import { ScorecardMatrix } from "../components/ScorecardMatrix";
import { useConnection } from "../app/state";
import { useProviders, useScorecard } from "../lib/api";
import { unmeasuredLabel } from "../lib/status";

export function Scorecard() {
  const { active } = useConnection();
  const [failingOnly, setFailingOnly] = useState(false);
  const { data, isLoading, isError, error, refetch } = useScorecard(active, failingOnly);
  const providers = useProviders();

  const scopeLabel =
    active === "all"
      ? "all connections"
      : (providers.data?.connections?.find((c) => c.id === active)?.label ?? active);

  if (isError) {
    return <ErrorState title="Couldn't load the scorecard" error={error} onRetry={refetch} />;
  }
  if (isLoading || !data) {
    return <div role="status" style={{ padding: "24px 28px", color: "var(--muted)" }}>Loading scorecard…</div>;
  }

  return (
    <div className="hg-screen" style={{ padding: "24px 28px" }}>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 4 }}>
        <h1 style={{ margin: 0, fontSize: 22, fontWeight: 700, letterSpacing: "-0.02em" }}>Hygiene scorecard</h1>
        <span style={{ fontSize: 12, color: "var(--muted)" }}>
          {data.compliance_pct == null
            ? `Fleet compliance not measured (${unmeasuredLabel(data.compliance_unmeasured_reason)})`
            : `${data.compliance_pct}% fleet compliance · mean of ${data.measured_repo_count} measured repo${
                data.measured_repo_count === 1 ? "" : "s"
              }`}{" "}
          · {data.clear_count}/{data.repo_count} clear
        </span>
      </div>
      <p style={{ margin: "0 0 16px", fontSize: 13, color: "var(--muted)" }}>
        Active policy evaluated against every repo in {scopeLabel}.
      </p>

      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 16 }}>
        <span style={{ fontSize: 11, fontWeight: 600, color: "var(--muted)", textTransform: "uppercase", letterSpacing: "0.05em" }}>
          Top drift
        </span>
        {(data.rollup ?? []).map((ro) => (
          <span
            key={ro.label}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12,
              background: "var(--fail-bg)",
              color: "var(--fail)",
              borderRadius: 14,
              padding: "3px 11px",
              fontWeight: 500,
            }}
          >
            <span className="mono" style={{ fontWeight: 700 }}>
              {ro.count}
            </span>{" "}
            {ro.label}
          </span>
        ))}
        <button
          onClick={() => setFailingOnly((f) => !f)}
          aria-pressed={failingOnly}
          style={{
            marginLeft: "auto",
            display: "flex",
            alignItems: "center",
            gap: 7,
            cursor: "pointer",
            fontSize: 12,
            fontWeight: 600,
            color: "var(--fg-2)",
            border: "1px solid var(--border)",
            borderRadius: 6,
            padding: "5px 11px",
            background: failingOnly ? "var(--hover)" : "var(--surface)",
            fontFamily: "inherit",
          }}
        >
          <span aria-hidden="true" style={{ width: 8, height: 8, borderRadius: 2, background: failingOnly ? "var(--fail)" : "var(--border)" }} />
          {failingOnly ? "Failing only" : "All cells"}
        </button>
      </div>

      {(data.rows ?? []).length === 0 ? (
        // Zero results say so (spec 014): an empty grid reads as a rendering failure.
        <p
          role="status"
          data-testid="scorecard-empty"
          style={{ border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)", padding: "18px 16px", fontSize: 13, color: "var(--fg-2)", margin: 0 }}
        >
          {failingOnly
            ? "No repository has a failing check in this scope. Switch to “All cells” to see every repository."
            : "No repositories in this scope yet. Add a connection on the Providers screen; repositories appear after its first sync."}
        </p>
      ) : (
        <ScorecardMatrix data={data} failingOnly={failingOnly} scope={active} />
      )}

      <div style={{ display: "flex", gap: 18, marginTop: 12, fontSize: 11, color: "var(--muted)", flexWrap: "wrap" }}>
        <span>
          <span style={{ color: "var(--pass)" }}>●</span> pass
        </span>
        <span>
          <span style={{ color: "var(--fail)" }}>✕</span> fail
        </span>
        <span>
          <span style={{ color: "var(--unknown)" }}>○</span> unknown (hover a repo for the reason)
        </span>
        <span>
          <span style={{ color: "var(--warn)" }}>◐</span> remediation in flight
        </span>
        <span>
          <span style={{ color: "var(--muted)" }}>⊘</span> suppressed (.hangar.json)
        </span>
        <span>
          Score = passes ÷ (enabled − suppressed); unknowns stay in the denominator.{" "}
          <Link to="/catalog" style={{ color: "inherit" }}>
            Check catalog
          </Link>
        </span>
        <span>Click a repo to drill in →</span>
        <span>Click a check's fail count to plan a bulk fix.</span>
      </div>

      <BulkRuns />
    </div>
  );
}
