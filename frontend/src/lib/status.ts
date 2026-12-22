/* Status → glyph/color/label and hygiene-color helpers — mirrors the prototype `viz`
   and `hygColor`. Color is the ONLY semantic signal (status-only color). */

import type { components } from "./api-types";

// Derived from the generated OpenAPI contract — no hand-drifted types (Constitution VII).
export type FindingStatus = components["schemas"]["FindingStatus"];
export type Tone = components["schemas"]["Tone"];
export type Determination = components["schemas"]["Determination"];
export type UnknownReason = components["schemas"]["UnknownReason"];
export type UnmeasuredReason = components["schemas"]["UnmeasuredReason"];
export type ScoreBreakdown = components["schemas"]["ScoreBreakdown"];

export interface Viz {
  color: string;
  glyph: string;
  label: string;
}

export function viz(status: FindingStatus): Viz {
  switch (status) {
    case "pass":
      return { color: "var(--pass)", glyph: "●", label: "Pass" };
    case "fail":
      return { color: "var(--fail)", glyph: "✕", label: "Failing" };
    case "unknown":
      return { color: "var(--unknown)", glyph: "○", label: "Unknown" };
    case "working":
      return { color: "var(--warn)", glyph: "◐", label: "Working" };
    case "pending":
      return { color: "var(--warn)", glyph: "◐", label: "PR open" };
    case "suppressed":
      // Opted out via .hangar.json — muted, distinct from a fail or a pass (honest state).
      return { color: "var(--muted)", glyph: "⊘", label: "Suppressed" };
    case "not_applicable":
      // Does not apply to this repository (spec 018): neutral, never a pass, never a fail.
      return { color: "var(--muted)", glyph: "–", label: "Not applicable" };
  }
}

/** Hygiene color thresholds (prototype `hygColor`): ≥85 pass, ≥65 warn, else fail.
    A null score (not measured) is muted — never colored as a result. */
export function hygColor(pct: number | null | undefined): string {
  if (pct == null) return "var(--muted)";
  if (pct >= 85) return "var(--pass)";
  if (pct >= 65) return "var(--warn)";
  return "var(--fail)";
}

export function toneColor(tone: Tone): string {
  switch (tone) {
    case "pass":
      return "var(--pass)";
    case "warn":
      return "var(--warn)";
    case "fail":
      return "var(--fail)";
    case "unknown":
      return "var(--unknown)";
    case "neutral":
      return "var(--fg)";
  }
}

/** CI glyph/color (prototype repo rows). */
// Each CI state has its own glyph: pass and fail must not differ by color alone (spec 014).
export function ciViz(ci: string): { color: string; glyph: string; title: string } {
  if (ci === "pass") return { color: "var(--pass)", glyph: "✓", title: "passing" };
  if (ci === "fail") return { color: "var(--fail)", glyph: "✕", title: "failing" };
  return { color: "var(--muted)", glyph: "–", title: "no CI" };
}

/** A score for display: "87%", or an em dash when nothing was measured. */
export function formatPct(pct: number | null | undefined): string {
  return pct == null ? "—" : `${pct}%`;
}

/** Why a score is null — shown instead of a misleading 100% or 0% (spec 004). */
export function unmeasuredLabel(reason: UnmeasuredReason | null | undefined): string {
  switch (reason) {
    case "no_enabled_checks":
      return "no checks enabled";
    case "all_suppressed":
      return "every check suppressed";
    case "none_applicable":
      return "no scored check applies";
    case "nothing_determined":
      return "nothing could be determined";
    case "awaiting_evaluation":
      return "awaiting the next sync";
    case "no_repos":
      return "no repos";
    case "no_measured_repos":
      return "no repo measured";
    default:
      return "not measured";
  }
}

export function unknownReasonLabel(reason: UnknownReason | null | undefined): string {
  switch (reason) {
    case "missing_permission":
      return "Missing permission";
    case "unavailable":
      return "Unavailable on this provider";
    case "not_evaluated":
      return "Not evaluated";
    case "applicability_undetermined":
      return "Applicability undetermined";
    case "override_without_subject":
      return "Override: nothing to inspect";
    default:
      return "Undeterminable";
  }
}

/** What a finding rests on — "Verified pass" vs a demo "Simulated fix", and why unknown. */
export function determinationLabel(
  det: Determination | null | undefined,
  reason?: UnknownReason | null,
): string {
  switch (det) {
    case "verified_pass":
      return "Verified pass";
    case "remediated":
      // Only a demo connection yields this (spec 009): a live fix is verified by a read.
      return "Simulated fix (demo)";
    case "pending":
      return "Fix PR open";
    case "working":
      return "Submitting";
    case "fail":
      return "Failing";
    case "suppressed":
      return "Suppressed";
    case "not_applicable":
      return "Not applicable";
    case "unknown":
      return unknownReasonLabel(reason);
    default:
      return "";
  }
}

/** "26 ÷ 30 scored · coverage 97%" — the numerator, denominator and coverage behind a score. */
export function scoreExplanation(score: ScoreBreakdown | null | undefined): string {
  if (!score) return "";
  if (!score.measured) return `Not measured: ${unmeasuredLabel(score.unmeasured_reason)}`;
  const parts = [`${score.numerator} ÷ ${score.denominator} scored`];
  if (score.coverage_pct != null) parts.push(`coverage ${score.coverage_pct}%`);
  if (score.suppressed) parts.push(`${score.suppressed} suppressed`);
  // Checks that do not apply (spec 018) are in neither side of the fraction either.
  if (score.not_applicable) parts.push(`${score.not_applicable} not applicable`);
  if (score.repo_accepted?.length) parts.push(`${score.repo_accepted.length} accepted for this repo`);
  // Preview checks (issue #263) are evaluated but in neither side of the fraction.
  if (score.preview) parts.push(`${score.preview} preview, not scored`);
  if (score.stale) parts.push("stale");
  return parts.join(" · ");
}
