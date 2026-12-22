/* Repo drill-down (/repos/:connectionId/:id) — header, activity strip, grouped policy checks with the
   remediation control + remediation-pending overlay (Story 3; FR-005a, FR-011–FR-018). Preview
   checks (issue #263) are shown, labelled "Preview · not scored", and can be accepted into this
   repo's own score — or withdrawn from it — after an impact preview. A check that does not
   apply to this repo (spec 018) is shown as "Not applicable" with the facts or the operator
   override behind it; the operator can override applicability either way, with a reason. */

import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import {
  AcceptanceDialog,
  type AcceptancePlan,
  PreviewChip,
  ScoreHistory,
  acceptanceButtonStyle,
} from "../components/CheckAcceptance";
import { ApplicabilityChip, OverrideDialog } from "../components/ApplicabilityOverride";
import { ErrorState } from "../components/ErrorState";
import { RemediationControl, RemediationStatus } from "../components/RemediationControl";
import { TierBadge } from "../components/widgets";
import { type CheckApplicability, type TraitFact, useRepoDetail } from "../lib/api";
import {
  ciViz,
  determinationLabel,
  formatPct,
  hygColor,
  toneColor,
  unknownReasonLabel,
  unmeasuredLabel,
  viz,
  type FindingStatus,
  type Tone,
  type UnknownReason,
} from "../lib/status";

const ALERT_COLOR: Record<string, { color: string; bg: string }> = {
  critical: { color: "var(--fail)", bg: "var(--fail-bg)" },
  high: { color: "var(--warn)", bg: "var(--warn-bg)" },
  moderate: { color: "var(--fg-2)", bg: "var(--surface-2)" },
  low: { color: "var(--muted)", bg: "var(--surface-2)" },
};

export function RepoDetail() {
  const { connectionId, id } = useParams();
  const navigate = useNavigate();
  const { data, isLoading, isError, error, refetch } = useRepoDetail(connectionId, id);
  const { hash, key: locationKey } = useLocation();
  const [accepting, setAccepting] = useState<{ title: string; plan: AcceptancePlan } | null>(null);
  const [overriding, setOverriding] = useState<{
    checkId: string;
    label: string;
    existing: CheckApplicability["override"];
  } | null>(null);

  // Deep link to one check (`#check-<id>`, used by the first-run guide): once the checks have
  // rendered, bring that row into view and move focus to it, so a reload or a shared link lands
  // on the finding — by keyboard too.
  useEffect(() => {
    if (!data || !hash.startsWith("#check-")) return;
    const el = document.getElementById(decodeURIComponent(hash.slice(1)));
    if (el) {
      el.scrollIntoView?.({ block: "center" });
      el.focus({ preventScroll: true });
    }
  }, [data, hash]);

  if (isError) {
    return <ErrorState title="Couldn't load this repository" error={error} onRetry={refetch} />;
  }
  if (isLoading || !data) {
    return <div role="status" style={{ padding: "24px 28px", color: "var(--muted)" }}>Loading repo…</div>;
  }

  const ci = ciViz(data.ci ?? "none");
  const prs = data.pull_requests ?? [];
  const alerts = data.alerts ?? [];

  return (
    <div className="hg-screen" style={{ padding: "24px 28px", maxWidth: 1000 }}>
      <button
        type="button"
        // A deep link opened fresh has no in-app history: go to the overview, never off-site.
        onClick={() => (locationKey === "default" ? navigate("/") : navigate(-1))}
        style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--muted)", cursor: "pointer", marginBottom: 14, background: "transparent", border: "none", padding: 0, fontFamily: "inherit" }}
      >
        ← Back
      </button>

      <div style={{ display: "flex", alignItems: "flex-start", gap: 16, marginBottom: 22 }}>
        <div style={{ flex: 1 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <h1 className="mono" style={{ margin: 0, fontSize: 23, fontWeight: 700, letterSpacing: "-0.02em" }}>
              {data.id}
            </h1>
            <span
              className="mono"
              style={{ fontSize: 10, color: "var(--muted)", border: "1px solid var(--border)", borderRadius: 4, padding: "2px 8px" }}
            >
              {data.connection_label}
            </span>
            {data.read_only && (
              <span style={{ fontSize: 10, fontWeight: 600, color: "var(--warn)", background: "var(--warn-bg)", borderRadius: 4, padding: "2px 8px" }}>
                read-only · deep-link only
              </span>
            )}
          </div>
          <p style={{ margin: "6px 0 0", fontSize: 13, color: "var(--muted)" }}>{data.description}</p>
        </div>
        <div style={{ flex: "none", textAlign: "right" }}>
          <div className="mono" style={{ fontSize: 34, fontWeight: 700, lineHeight: 1, color: hygColor(data.hygiene_pct) }}>
            {formatPct(data.hygiene_pct)}
          </div>
          <div style={{ fontSize: 10, color: "var(--muted)", textTransform: "uppercase", letterSpacing: "0.06em", marginTop: 3 }}>
            hygiene · {data.pass_count}
          </div>
          <ScoreBreakdownLine score={data.score} />
        </div>
      </div>

      {/* activity strip */}
      <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 16, marginBottom: 24, alignItems: "start" }}>
        <div style={{ border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)", overflow: "hidden" }}>
          <div
            style={{
              padding: "10px 15px",
              fontSize: 11,
              fontWeight: 600,
              textTransform: "uppercase",
              letterSpacing: "0.05em",
              color: "var(--muted)",
              borderBottom: "1px solid var(--border)",
              background: "var(--surface-2)",
              display: "flex",
              justifyContent: "space-between",
            }}
          >
            <span>Open pull requests</span>
            <span className="mono" style={{ color: "var(--fg-2)" }}>
              {data.open_prs}
            </span>
          </div>
          {prs.map((pr, i) => (
            <div key={i} style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 15px", borderBottom: "1px solid var(--border-2)" }}>
              {(() => {
                const isBot = pr.kind === "dependabot" || pr.kind === "renovate";
                const source = pr.kind === "renovate" ? "Renovate" : pr.kind === "dependabot" ? "Dependabot" : "Human";
                return (
                  <span
                    title={`${source} PR`}
                    style={{ fontSize: 11, width: 14, textAlign: "center", color: isBot ? "var(--warn)" : "var(--fg-2)" }}
                  >
                    {isBot ? "⚙" : "↗"}
                  </span>
                );
              })()}
              {pr.url ? (
                <a
                  href={pr.url}
                  target="_blank"
                  rel="noreferrer"
                  style={{ flex: 1, fontSize: 13, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: "var(--fg)", textDecoration: "none" }}
                >
                  {pr.title}
                </a>
              ) : (
                <span style={{ flex: 1, fontSize: 13, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{pr.title}</span>
              )}
              <span style={{ fontSize: 11, fontWeight: 600, color: toneColor((pr.status_tone as Tone) ?? "neutral") }}>
                {pr.status}
              </span>
              <span className="mono" style={{ fontSize: 10, color: "var(--muted)" }}>
                {pr.age}
              </span>
            </div>
          ))}
          {prs.length === 0 && (
            <div style={{ padding: "14px 15px", fontSize: 12, color: "var(--muted)" }}>
              {(data.open_prs ?? 0) > 0
                ? `${data.open_prs} open pull request${data.open_prs === 1 ? "" : "s"} — open the repo on the provider to review.`
                : "No open pull requests."}
            </div>
          )}
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)", padding: "13px 15px" }}>
            <div style={{ fontSize: 11, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--muted)", marginBottom: 8 }}>
              CI · default branch
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
              <span aria-hidden="true" style={{ fontSize: 14, color: ci.color }}>{ci.glyph}</span>
              <span style={{ fontSize: 14, fontWeight: 600, color: ci.color }}>
                {data.ci === "pass" ? "Passing" : data.ci === "fail" ? "Failing" : "No CI configured"}
              </span>
            </div>
          </div>
          <div style={{ border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)", padding: "13px 15px" }}>
            <div style={{ fontSize: 11, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--muted)", marginBottom: 8 }}>
              Security alerts
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {alerts.map((al) => {
                const c = ALERT_COLOR[al.severity ?? "low"];
                return (
                  <span key={al.severity} className="mono" style={{ fontSize: 12, fontWeight: 600, color: c.color, background: c.bg, borderRadius: 5, padding: "3px 9px" }}>
                    {al.count} {al.severity}
                  </span>
                );
              })}
              {alerts.length === 0 && <span style={{ fontSize: 12, color: "var(--pass)" }}>No open alerts</span>}
            </div>
          </div>
        </div>
      </div>

      {/* policy checks & remediation */}
      <div style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--muted)", marginBottom: 10 }}>
        Policy checks & remediation
      </div>
      {(data.check_groups ?? []).map((grp) => (
        <div key={grp.group} style={{ marginBottom: 16 }}>
          <div style={{ fontSize: 11, fontWeight: 600, color: "var(--fg-2)", marginBottom: 7 }}>{grp.group}</div>
          <div style={{ border: "1px solid var(--border)", borderRadius: 8, overflow: "hidden", background: "var(--surface)" }}>
            {(grp.checks ?? []).map((c) => {
              const v = viz((c.status as FindingStatus) ?? "fail");
              return (
                <div
                  key={c.id}
                  id={`check-${c.id}`}
                  tabIndex={-1}
                  data-testid={`check-row-${c.id}`}
                  className="hg-check-row"
                  style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 13, padding: "12px 16px", borderBottom: "1px solid var(--border-2)" }}
                >
                  <span aria-hidden="true" style={{ fontSize: 14, width: 16, textAlign: "center", color: v.color, flex: "none" }}>{v.glyph}</span>
                  <span className="sr-only">{v.label}:</span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
                      <span style={{ fontWeight: 600, fontSize: 13 }}>{c.label}</span>
                      <TierBadge label={c.tier_label ?? ""} />
                      <span data-testid={`determination-${c.id}`} style={{ fontSize: 10, color: v.color }}>
                        {determinationLabel(c.determination, c.unknown_reason)}
                      </span>
                      {c.scored === false && <PreviewChip />}
                      <ApplicabilityChip applicability={c.applicability} />
                      {c.accepted_scope === "repo" && (
                        <PreviewChip label="Preview · accepted for this repo" />
                      )}
                      <Link
                        to={`/catalog#check-${c.id}`}
                        className="mono"
                        style={{ fontSize: 10, color: "var(--muted)" }}
                        title="How this check is observed on each provider"
                      >
                        {c.id}
                      </Link>
                    </div>
                    <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>{c.evidence}</div>
                    <ApplicabilityDetail applicability={c.applicability} />
                    <RemediationStatus check={c} />
                  </div>
                  {c.policy_state === "preview" && (
                    <button
                      type="button"
                      style={{
                        ...acceptanceButtonStyle,
                        padding: "4px 10px",
                        fontSize: 11,
                        background: "var(--surface-2)",
                        color: "var(--fg)",
                        border: "1px solid var(--border)",
                      }}
                      aria-label={
                        c.accepted_scope === "repo"
                          ? `Withdraw ${c.label} from this repo's score`
                          : `Accept ${c.label} into this repo's score`
                      }
                      onClick={() => {
                        const repos = [{ connection_id: connectionId!, repo_id: data.id! }];
                        setAccepting(
                          c.accepted_scope === "repo"
                            ? {
                                title: `Withdraw “${c.label}” from ${data.id}`,
                                plan: { withdraw: true, body: { check_ids: [c.id!], repos } },
                              }
                            : {
                                title: `Accept “${c.label}” for ${data.id}`,
                                plan: { body: { scope: "repo", check_ids: [c.id!], repos } },
                              },
                        );
                      }}
                    >
                      {c.accepted_scope === "repo" ? "Withdraw…" : "Accept for this repo…"}
                    </button>
                  )}
                  {(c.applicability?.rule || c.applicability?.override) && (
                    <button
                      type="button"
                      style={{
                        ...acceptanceButtonStyle,
                        padding: "4px 10px",
                        fontSize: 11,
                        background: "var(--surface-2)",
                        color: "var(--fg)",
                        border: "1px solid var(--border)",
                      }}
                      aria-label={`Applicability of ${c.label} on this repo`}
                      onClick={() =>
                        setOverriding({
                          checkId: c.id!,
                          label: c.label ?? c.id!,
                          existing: c.applicability?.override ?? null,
                        })
                      }
                    >
                      Applicability…
                    </button>
                  )}
                  {c.status !== "not_applicable" && (
                    <RemediationControl connectionId={connectionId!} repoId={data.id!} check={c} />
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ))}

      <RepositoryFacts traits={data.traits ?? []} />

      <div style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--muted)", margin: "22px 0 8px" }}>
        Score history
      </div>
      <ScoreHistory
        events={data.score_history ?? []}
        empty="The set of checks this repo is scored on has not changed."
        repoContext
      />

      {accepting && (
        <AcceptanceDialog title={accepting.title} plan={accepting.plan} onClose={() => setAccepting(null)} />
      )}
      {overriding && (
        <OverrideDialog
          checkId={overriding.checkId}
          label={overriding.label}
          repos={[{ connection_id: connectionId!, repo_id: data.id! }]}
          existing={overriding.existing}
          onClose={() => setOverriding(null)}
        />
      )}
    </div>
  );
}

/** Why a check applies or not: the rule and the facts behind a derived answer, or the
    operator's override with its reason (spec 018). Universal checks show nothing. */
function ApplicabilityDetail({ applicability }: { applicability: CheckApplicability | undefined }) {
  if (!applicability || applicability.source === "universal") return null;
  const o = applicability.override;
  return (
    <div data-testid="applicability-detail" style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>
      {o ? (
        <>
          Operator override by {o.by}: “{o.reason}”
          {applicability.rule ? ` · rule: ${applicability.rule.description}` : ""}
        </>
      ) : (
        <>
          {applicability.rule ? `Applies to: ${applicability.rule.description}. ` : ""}
          {applicability.evidence}
        </>
      )}
    </div>
  );
}

/** The repository facts observed at the last sync, which decide where rule-bearing checks
    apply (spec 018). An undetermined fact is shown as such, never as true or false. */
function RepositoryFacts({ traits }: { traits: TraitFact[] }) {
  if (traits.length === 0) return null;
  return (
    <>
      <div style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--muted)", margin: "22px 0 8px" }}>
        Repository facts
      </div>
      <ul
        data-testid="repository-facts"
        style={{ margin: 0, padding: 0, listStyle: "none", border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)" }}
      >
        {traits.map((t) => (
          <li
            key={t.id}
            data-testid={`fact-${t.id}`}
            style={{ display: "flex", gap: 10, alignItems: "baseline", fontSize: 12, padding: "8px 15px", borderBottom: "1px solid var(--border-2)" }}
          >
            <span style={{ fontWeight: 600, width: 200, flex: "none" }} title={t.description}>
              {t.label}
            </span>
            <span className="mono" style={{ width: 90, flex: "none", color: t.value == null ? "var(--unknown)" : "var(--fg)" }}>
              {t.value == null ? "undetermined" : t.value ? "yes" : "no"}
            </span>
            <span style={{ color: "var(--muted)", fontSize: 11 }}>
              {t.evidence}
              {t.value == null && t.reason ? ` (${unknownReasonLabel(t.reason).toLowerCase()})` : ""}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

type RepoScore = NonNullable<ReturnType<typeof useRepoDetail>["data"]>["score"];

/** The numerator, denominator, coverage and unknown reasons behind the headline score (spec 004). */
function ScoreBreakdownLine({ score }: { score: RepoScore }) {
  if (!score) return null;
  const unknownBy = Object.entries(score.unknown_by_reason ?? {}).filter(([, n]) => (n ?? 0) > 0);
  return (
    <div data-testid="score-breakdown" style={{ fontSize: 11, color: "var(--muted)", marginTop: 6, lineHeight: 1.5 }}>
      {score.measured ? (
        <div>
          {score.numerator} ÷ {score.denominator} scored · coverage {score.coverage_pct}%
          {score.not_applicable ? ` · ${score.not_applicable} not applicable` : ""}
        </div>
      ) : (
        <div>Not measured: {unmeasuredLabel(score.unmeasured_reason)}</div>
      )}
      {(score.pending ?? 0) + (score.remediated ?? 0) > 0 && (
        <div>
          {score.remediated ? `${score.remediated} simulated fix (demo)` : ""}
          {score.remediated && score.pending ? " · " : ""}
          {score.pending ? `${score.pending} fix PR open` : ""}
        </div>
      )}
      {unknownBy.length > 0 && (
        <div>
          {score.unknown} unknown:{" "}
          {unknownBy.map(([r, n]) => `${n} ${unknownReasonLabel(r as UnknownReason).toLowerCase()}`).join(", ")}
        </div>
      )}
      {(score.repo_accepted ?? []).length > 0 && (
        <div data-testid="score-repo-accepted">
          also scored here: {(score.repo_accepted ?? []).join(", ")} (accepted for this repo)
        </div>
      )}
      {(score.preview ?? 0) > 0 && (
        <div data-testid="score-preview">
          {score.preview} preview check{score.preview === 1 ? "" : "s"} not scored
          {score.preview_fail ? ` (${score.preview_fail} failing)` : ""}
        </div>
      )}
      {score.stale && <div style={{ color: "var(--warn)" }}>stale: last read is older than the sync interval</div>}
    </div>
  );
}
