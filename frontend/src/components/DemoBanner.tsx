/* Demo banner (spec 014 FR-006). Shown on every screen of an instance that holds demo
   fixtures, from GET /api/v1/first-run's structured demo summary — never inferred from labels.
   Says that actions are simulated and nothing reaches a provider, names a mix of fixtures and
   live connections, and links to leaving the demo. */

import { docsUrl, useFirstRun } from "../lib/api";

export function DemoBanner() {
  const fr = useFirstRun();
  const demo = fr.data?.demo;
  if (!demo || demo.fixture_connections === 0) return null;
  return (
    <div
      role="note"
      aria-label="Demo data"
      data-testid="demo-banner"
      style={{
        flex: "none",
        padding: "8px 18px",
        fontSize: 12,
        color: "var(--fg)",
        background: "var(--surface-2)",
        borderBottom: "1px solid var(--border)",
      }}
    >
      <strong>Demo — simulated data.</strong> {demo.fixture_connections} connection
      {demo.fixture_connections === 1 ? " is a fixture" : "s are fixtures"} served by an offline simulator. Every
      action on them is labelled simulated; nothing is read from or written to a provider.{" "}
      {demo.mixed && (
        <>
          <strong>
            This instance mixes demo fixtures with {demo.live_connections} live connection
            {demo.live_connections === 1 ? "" : "s"}
          </strong>{" "}
          — fixture rows are labelled Demo; separate them before relying on fleet totals.{" "}
        </>
      )}
      <a href={docsUrl("docs/quickstart.md#leave-the-demo")} target="_blank" rel="noreferrer" style={{ color: "inherit", fontWeight: 600 }}>
        Leave the demo ↗<span className="sr-only"> (opens the guide in a new tab)</span>
      </a>
    </div>
  );
}
