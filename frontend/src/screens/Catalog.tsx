/* Check catalog & policy (/catalog) — grouped checks, enable toggles, tier badges,
   cooldown target, per-check pass-rate bar. Edits recompute the scorecard live
   (Constitution IV, SC-005). Checks added since the policy was last reviewed are preview
   (issue #263): listed in a "new checks" notice, labelled, never scored until an operator
   accepts them — with the impact previewed before the confirm. A check with an applicability
   rule (spec 018) says which repositories it applies to and on how many it does not; the
   operator can override applicability for chosen repos, with a reason. */

import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import {
  AcceptanceDialog,
  type AcceptancePlan,
  PreviewChip,
  ScoreHistory,
  acceptanceButtonStyle,
} from "../components/CheckAcceptance";
import { OverrideDialog } from "../components/ApplicabilityOverride";
import { ErrorState } from "../components/ErrorState";
import { hygColor } from "../lib/status";
import { useCatalog, usePolicyPatch, useScoreHistory, useScorecard } from "../lib/api";

const ACCEPT_BTN = {
  ...acceptanceButtonStyle,
  padding: "4px 10px",
  fontSize: 11,
  background: "var(--surface-2)",
  color: "var(--fg)",
  border: "1px solid var(--border)",
} as const;

function installPlan(checkIds: string[]): AcceptancePlan {
  return { body: { scope: "install", check_ids: checkIds } };
}

export function Catalog() {
  const { data, isLoading, isError, error, refetch } = useCatalog();
  const patch = usePolicyPatch();
  const history = useScoreHistory();
  const { hash } = useLocation();
  const [accepting, setAccepting] = useState<{ title: string; plan: AcceptancePlan } | null>(null);
  const [overriding, setOverriding] = useState<{ checkId: string; label: string } | null>(null);
  // The repos an override can name: every repo on the scorecard (all connections).
  const scorecard = useScorecard("all", false);
  const candidates = (scorecard.data?.rows ?? []).map((r) => ({
    connection_id: r.connection_id as string,
    repo_id: r.repo_id as string,
  }));

  // Repo Detail links each finding to `/catalog#check-<id>`; land on that row once it renders.
  useEffect(() => {
    if (!hash || !data) return;
    document.getElementById(hash.slice(1))?.scrollIntoView?.({ block: "center" });
  }, [hash, data]);

  if (isError) {
    return <ErrorState title="Couldn't load the catalog" error={error} onRetry={refetch} />;
  }
  if (isLoading || !data) {
    return <div role="status" style={{ padding: "24px 28px", color: "var(--muted)" }}>Loading catalog…</div>;
  }

  return (
    <div style={{ padding: "24px 28px", maxWidth: 920 }}>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", marginBottom: 4 }}>
        <h1 style={{ margin: 0, fontSize: 22, fontWeight: 700, letterSpacing: "-0.02em" }}>Check catalog & policy</h1>
        <span style={{ fontSize: 12, color: "var(--muted)" }}>
          {data.enabled_count} of {data.total_count} checks active
        </span>
      </div>
      <p style={{ margin: "0 0 20px", fontSize: 13, color: "var(--muted)" }}>
        The catalog is data, not UI. Toggle a check into the fleet-wide policy or set its target — the
        scorecard recomputes live.
      </p>

      {data.preview_count > 0 && (
        <section
          aria-labelledby="new-checks-heading"
          data-testid="new-checks-notice"
          style={{
            border: "1px solid var(--warn)",
            background: "var(--warn-bg)",
            borderRadius: 8,
            padding: "12px 16px",
            marginBottom: 22,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
            <h2 id="new-checks-heading" style={{ margin: 0, fontSize: 14, fontWeight: 700 }}>
              {data.preview_count} new check{data.preview_count === 1 ? "" : "s"} since your policy
            </h2>
            {data.preview_count > 1 && (
              <button
                type="button"
                style={ACCEPT_BTN}
                onClick={() =>
                  setAccepting({
                    title: `Accept ${data.preview_count} new checks`,
                    plan: installPlan(data.new_checks.map((c) => c.id)),
                  })
                }
              >
                Accept all…
              </button>
            )}
          </div>
          <p style={{ margin: "4px 0 10px", fontSize: 12, color: "var(--fg-2)" }}>
            Your policy covers catalog version {data.policy_catalog_version}; the catalog is at version{" "}
            {data.catalog_version}. These checks are evaluated at each repo's sync and shown on its page, but no
            score counts them until you accept them — fleet-wide here, or for one repo from its page. A repo
            last synced by an earlier Hangar version has not been evaluated on them yet: it is, at its next sync.
          </p>
          <ul style={{ margin: 0, padding: 0, listStyle: "none" }}>
            {data.new_checks.map((c) => (
              <li
                key={c.id}
                data-testid={`new-check-${c.id}`}
                style={{ display: "flex", alignItems: "center", gap: 10, padding: "5px 0", fontSize: 12 }}
              >
                <span style={{ fontWeight: 600 }}>{c.label}</span>
                <span style={{ color: "var(--muted)" }}>{c.group}</span>
                <span
                  className="mono"
                  style={{ fontSize: 9, color: "var(--muted)", border: "1px solid var(--border)", borderRadius: 3, padding: "1px 6px", textTransform: "uppercase" }}
                >
                  {c.tier_label}
                </span>
                <span style={{ color: "var(--muted)", fontSize: 11 }}>
                  catalog v{c.introduced_in}
                  {c.repo_accepted_count ? ` · accepted by ${c.repo_accepted_count} repo${c.repo_accepted_count === 1 ? "" : "s"}` : ""}
                </span>
                <button
                  type="button"
                  style={{ ...ACCEPT_BTN, marginLeft: "auto" }}
                  aria-label={`Accept ${c.label} into the score`}
                  onClick={() => setAccepting({ title: `Accept “${c.label}” fleet-wide`, plan: installPlan([c.id]) })}
                >
                  Accept…
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {(data.groups ?? []).map((grp) => (
        <div key={grp.group} style={{ marginBottom: 22 }}>
          <div
            style={{
              fontSize: 11,
              fontWeight: 700,
              textTransform: "uppercase",
              letterSpacing: "0.06em",
              color: "var(--muted)",
              marginBottom: 8,
            }}
          >
            {grp.group}
          </div>
          <div style={{ border: "1px solid var(--border)", borderRadius: 8, overflow: "hidden", background: "var(--surface)" }}>
            {(grp.checks ?? []).map((c) => {
              // Out of the repos the check applies to (spec 018): one it does not apply to is
              // neither a pass nor a miss, so it leaves the denominator too. No such repo →
              // nothing measured: a muted empty bar, never a 100% (spec 004).
              const notApplicable = c.not_applicable_count ?? 0;
              const applicable = Math.max(0, (c.repo_count ?? 0) - notApplicable);
              const pct = applicable ? Math.round(((c.pass_count ?? 0) / applicable) * 100) : null;
              const observations = c.observations ?? [];
              return (
                <div
                  key={c.id}
                  id={`check-${c.id}`}
                  style={{
                    scrollMarginTop: 60,
                    background: hash === `#check-${c.id}` ? "var(--hover)" : undefined,
                    display: "flex",
                    alignItems: "center",
                    gap: 14,
                    padding: "12px 16px",
                    borderBottom: "1px solid var(--border-2)",
                  }}
                >
                  {c.state === "preview" ? (
                    <button
                      type="button"
                      style={{ ...ACCEPT_BTN, flex: "none", width: 64, padding: "3px 0" }}
                      aria-label={`Accept ${c.label} into the score`}
                      onClick={() => setAccepting({ title: `Accept “${c.label}” fleet-wide`, plan: installPlan([c.id!]) })}
                    >
                      Accept…
                    </button>
                  ) : (
                  <button
                    type="button"
                    role="switch"
                    aria-checked={c.enabled}
                    aria-label={`${c.enabled ? "Disable" : "Enable"} ${c.label}`}
                    onClick={() => patch.mutate({ check_id: c.id!, enabled: !c.enabled })}
                    style={{
                      flex: "none",
                      width: 34,
                      height: 19,
                      borderRadius: 11,
                      border: "none",
                      background: c.enabled ? "var(--fg)" : "var(--border)",
                      display: "flex",
                      alignItems: "center",
                      padding: 2,
                      cursor: "pointer",
                      justifyContent: c.enabled ? "flex-end" : "flex-start",
                      transition: "background .15s",
                    }}
                  >
                    <div style={{ width: 15, height: 15, borderRadius: "50%", background: "#fff", boxShadow: "0 1px 2px rgba(0,0,0,.3)" }} />
                  </button>
                  )}
                  <div style={{ flex: 1, minWidth: 0, opacity: c.enabled || c.state === "preview" ? 1 : 0.45 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
                      <span style={{ fontWeight: 600, fontSize: 13 }}>{c.label}</span>
                      {c.doc_url && (
                        <a
                          href={c.doc_url}
                          target="_blank"
                          rel="noreferrer"
                          aria-label={`About the ${c.label} rule (opens documentation)`}
                          title={`About “${c.label}” — opens documentation`}
                          style={{ display: "inline-flex", color: "var(--muted)", flex: "none" }}
                        >
                          <svg
                            width="12" height="12" viewBox="0 0 24 24" fill="none"
                            stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"
                            strokeLinejoin="round" aria-hidden="true"
                          >
                            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
                            <polyline points="15 3 21 3 21 9" />
                            <line x1="10" y1="14" x2="21" y2="3" />
                          </svg>
                        </a>
                      )}
                      <span
                        className="mono"
                        style={{
                          fontSize: 9,
                          color: "var(--muted)",
                          border: "1px solid var(--border)",
                          borderRadius: 3,
                          padding: "1px 6px",
                          textTransform: "uppercase",
                          letterSpacing: "0.04em",
                        }}
                      >
                        {c.tier_label}
                      </span>
                      {c.state === "preview" && <PreviewChip />}
                    </div>
                    <div className="mono" style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>
                      {c.id}
                      {c.state === "preview" && (
                        <span style={{ fontFamily: "inherit" }}>
                          {" "}
                          · new in catalog v{c.introduced_in} · fails on {c.fail_count ?? 0} repo
                          {c.fail_count === 1 ? "" : "s"}
                          {c.repo_accepted_count ? ` · accepted by ${c.repo_accepted_count}` : ""}
                        </span>
                      )}
                    </div>
                    <div data-testid={`applies-to-${c.id}`} style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>
                      Applies to: {c.applies_when ? c.applies_when.description : "every repository"}
                      {c.not_applicable_count ? ` · not applicable on ${c.not_applicable_count} repo${c.not_applicable_count === 1 ? "" : "s"}` : ""}
                      {c.override_count ? ` · ${c.override_count} operator override${c.override_count === 1 ? "" : "s"}` : ""}
                    </div>
                    {observations.length > 0 && (
                      <details style={{ marginTop: 4, fontSize: 11, color: "var(--muted)" }}>
                        <summary style={{ cursor: "pointer" }}>How it is observed</summary>
                        <ul style={{ margin: "4px 0 0", paddingLeft: 16, lineHeight: 1.5 }}>
                          {observations.map((o) => (
                            <li key={o.provider} data-testid={`observation-${c.id}-${o.provider}`}>
                              <strong style={{ color: "var(--fg-2)" }}>{o.provider_name}</strong>:{" "}
                              {o.evaluated ? o.observation : "not evaluated on this provider"}
                              {o.capability ? ` · needs ${o.capability}` : ""}
                              {o.fallback ? ` · otherwise ${o.fallback}` : ""}
                              {o.best_tier_label ? ` · action: ${o.best_tier_label}` : ""}
                            </li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </div>
                  <button
                    type="button"
                    style={{ ...ACCEPT_BTN, flex: "none" }}
                    aria-label={`Applicability overrides for ${c.label}`}
                    onClick={() => setOverriding({ checkId: c.id!, label: c.label ?? c.id! })}
                  >
                    Overrides…
                  </button>
                  {c.has_target && (
                    <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                      <span style={{ fontSize: 11, color: "var(--muted)" }}>target</span>
                      <input
                        type="number"
                        min={0}
                        max={90}
                        defaultValue={c.target ?? 0}
                        onChange={(e) =>
                          patch.mutate({ check_id: c.id!, params: { target: Math.max(0, parseInt(e.target.value) || 0) } })
                        }
                        style={{
                          width: 52,
                          padding: "5px 7px",
                          border: "1px solid var(--border)",
                          borderRadius: 5,
                          background: "var(--surface-2)",
                          color: "var(--fg)",
                          fontSize: 12,
                          textAlign: "center",
                        }}
                      />
                      <span style={{ fontSize: 11, color: "var(--muted)" }}>days</span>
                    </div>
                  )}
                  <div style={{ flex: "none", width: 120, textAlign: "right" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 7, justifyContent: "flex-end" }}>
                      <div style={{ width: 44, height: 5, background: "var(--border)", borderRadius: 3, overflow: "hidden" }}>
                        <div data-testid={`pass-bar-${c.id}`} style={{ width: `${pct ?? 0}%`, height: "100%", background: hygColor(pct) }} />
                      </div>
                      <span
                        className="mono"
                        data-testid={`pass-count-${c.id}`}
                        title={`passes on ${c.pass_count ?? 0} of the ${applicable} repo${applicable === 1 ? "" : "s"} it applies to`}
                        style={{ fontSize: 11, color: "var(--fg-2)", width: 42, textAlign: "right" }}
                      >
                        {c.pass_count ?? 0}/{applicable}
                      </span>
                    </div>
                    {notApplicable > 0 && (
                      <div data-testid={`not-applicable-${c.id}`} style={{ fontSize: 10, color: "var(--muted)", marginTop: 2 }}>
                        {notApplicable} n/a
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ))}

      <section aria-labelledby="score-history-heading" style={{ marginTop: 10 }}>
        <h2
          id="score-history-heading"
          style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--muted)", margin: "0 0 8px" }}
        >
          Score history
        </h2>
        <ScoreHistory
          events={history.data?.events ?? []}
          empty="No change to the scored check set yet."
        />
      </section>

      {accepting && (
        <AcceptanceDialog title={accepting.title} plan={accepting.plan} onClose={() => setAccepting(null)} />
      )}
      {overriding && (
        <OverrideDialog
          checkId={overriding.checkId}
          label={overriding.label}
          candidates={candidates}
          onClose={() => setOverriding(null)}
        />
      )}
    </div>
  );
}
