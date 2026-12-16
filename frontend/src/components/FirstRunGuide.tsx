/* First-run guide (spec 014). Five steps from protected access to the safest next action on a
   failing check. Everything shown comes from GET /api/v1/first-run — the server derives each
   step from recorded state; nothing is inferred here (Constitution VII/VIII). A step's state is
   always spelled out in text and a glyph, never by color alone. */

import { Link } from "react-router-dom";
import { useToast } from "../app/state";
import { docsUrl, useFirstRun, useSyncConnection, type FirstRunAction, type FirstRunStep } from "../lib/api";
import { refreshMessage } from "../lib/freshness";

const TITLES: Record<FirstRunStep["id"], string> = {
  protect_access: "Protect access",
  encryption_key: "Encryption key",
  connect: "Connect read-only",
  first_sync: "First sync",
  review_finding: "Review a failing check",
};

export const STATE_TEXT: Record<FirstRunStep["state"], string> = {
  done: "Done",
  todo: "To do",
  waiting: "Waiting",
  attention: "Needs attention",
};

const STATE_GLYPH: Record<FirstRunStep["state"], { glyph: string; color: string }> = {
  done: { glyph: "✓", color: "var(--pass)" },
  todo: { glyph: "○", color: "var(--muted)" },
  waiting: { glyph: "◷", color: "var(--warn)" },
  attention: { glyph: "!", color: "var(--fail)" },
};

const linkStyle = { fontSize: 12, fontWeight: 600, color: "var(--fg)" } as const;

function StepActionView({ action }: { action: FirstRunAction }) {
  const sync = useSyncConnection();
  const { show } = useToast();
  if (action.kind === "retry_sync" && action.connection_id) {
    const id = action.connection_id;
    return (
      <button
        type="button"
        disabled={sync.isPending}
        onClick={() =>
          sync.mutate(id, {
            onSuccess: (r) => {
              const m = refreshMessage(r, "Sync");
              show(m.text, m.tone);
            },
            onError: (e) => show(e instanceof Error ? e.message : "Could not start the sync", "error"),
          })
        }
        style={{
          fontSize: 12,
          fontWeight: 600,
          padding: "4px 10px",
          borderRadius: 6,
          border: "1px solid var(--border)",
          background: "var(--surface)",
          color: "var(--fg)",
          cursor: sync.isPending ? "wait" : "pointer",
          fontFamily: "inherit",
        }}
      >
        {sync.isPending ? "Starting the sync…" : `↻ ${action.label}`}
      </button>
    );
  }
  const href = action.href ?? "";
  if (action.kind === "docs") {
    return (
      <a href={docsUrl(href)} target="_blank" rel="noreferrer" style={linkStyle}>
        {action.label} ↗<span className="sr-only"> (opens the guide in a new tab)</span>
      </a>
    );
  }
  if (href.startsWith("/")) {
    return (
      <Link to={href} style={linkStyle}>
        {action.label} →
      </Link>
    );
  }
  return (
    <a href={href} target="_blank" rel="noreferrer" style={linkStyle}>
      {action.label} ↗<span className="sr-only"> (opens the provider in a new tab)</span>
    </a>
  );
}

/** `collapsible`: render as a disclosure (used above a populated overview, so a finished-looking
    fleet is not pushed down by guidance); open by default in a demo, where it is the point. */
export function FirstRunGuide({ collapsible = false }: { collapsible?: boolean }) {
  const fr = useFirstRun();

  if (fr.isLoading) {
    return (
      <div role="status" style={{ fontSize: 13, color: "var(--muted)", margin: "0 0 18px" }}>
        Loading first-run steps…
      </div>
    );
  }
  if (fr.isError || !fr.data) {
    return (
      <section aria-labelledby="first-run-title" style={panelStyle}>
        <h2 id="first-run-title" style={titleStyle}>
          First run
        </h2>
        <p role="alert" style={{ fontSize: 13, color: "var(--fg-2)", margin: "0 0 10px" }}>
          Couldn't load the first-run steps.
        </p>
        <button type="button" onClick={() => fr.refetch()} style={retryStyle}>
          ↻ Try again
        </button>
      </section>
    );
  }

  const { steps, demo, target } = fr.data;
  const demoOnly = demo.fixture_connections > 0 && demo.live_connections === 0;
  const doneCount = steps.filter((st) => st.state === "done").length;
  const body = (
    <>
      {demoOnly && (
        <p style={{ fontSize: 12, color: "var(--fg-2)", margin: "0 0 10px" }}>
          This is the demo: the steps below describe a real instance. The finding it points at is a
          simulated fixture{target ? ` (${target.repo_id} · ${target.check_label})` : ""}.
        </p>
      )}
      <StepList steps={steps} />
    </>
  );
  if (collapsible) {
    return (
      <details data-testid="first-run" open={demoOnly} style={panelStyle}>
        <summary style={{ ...titleStyle, cursor: "pointer", margin: 0 }}>
          <span id="first-run-title">First run</span>{" "}
          <span style={{ fontSize: 12, fontWeight: 500, color: "var(--muted)" }}>
            — {doneCount} of {steps.length} steps done
          </span>
        </summary>
        <div style={{ marginTop: 8 }}>{body}</div>
      </details>
    );
  }
  return (
    <section aria-labelledby="first-run-title" data-testid="first-run" style={panelStyle}>
      <h2 id="first-run-title" style={titleStyle}>
        First run
      </h2>
      {body}
    </section>
  );
}

function StepList({ steps }: { steps: FirstRunStep[] }) {
  return (
    <>
      <ol style={{ margin: 0, padding: 0, listStyle: "none" }}>
        {steps.map((s, i) => {
          const g = STATE_GLYPH[s.state];
          return (
            <li
              key={s.id}
              data-step={s.id}
              data-state={s.state}
              style={{
                display: "flex",
                gap: 10,
                padding: "8px 0",
                borderTop: i === 0 ? "none" : "1px solid var(--border-2)",
              }}
            >
              <span aria-hidden="true" style={{ width: 16, textAlign: "center", fontWeight: 700, color: g.color, flex: "none" }}>
                {g.glyph}
              </span>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 13 }}>
                  <strong>
                    {i + 1}. {TITLES[s.id]}
                  </strong>{" "}
                  <span style={{ fontSize: 11, fontWeight: 600, color: g.color }}>— {STATE_TEXT[s.state]}</span>
                </div>
                <p style={{ margin: "2px 0 0", fontSize: 12, color: "var(--muted)", overflowWrap: "anywhere" }}>{s.detail}</p>
                {s.action && (
                  <div style={{ marginTop: 6 }}>
                    <StepActionView action={s.action} />
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </>
  );
}

const panelStyle = {
  border: "1px solid var(--border)",
  borderRadius: 8,
  background: "var(--surface)",
  padding: "14px 16px",
  margin: "0 0 20px",
  maxWidth: 720,
} as const;

const titleStyle = { margin: "0 0 8px", fontSize: 14, fontWeight: 700 } as const;

const retryStyle = {
  fontSize: 12,
  fontWeight: 600,
  padding: "4px 10px",
  borderRadius: 6,
  border: "1px solid var(--border)",
  background: "var(--surface)",
  color: "var(--fg)",
  cursor: "pointer",
  fontFamily: "inherit",
} as const;
