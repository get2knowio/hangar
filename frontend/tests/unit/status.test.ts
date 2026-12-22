import { describe, expect, it } from "vitest";
import {
  ciViz,
  determinationLabel,
  formatPct,
  hygColor,
  scoreExplanation,
  toneColor,
  unmeasuredLabel,
  viz,
} from "../../src/lib/status";

describe("viz", () => {
  it("maps each status to the prototype glyph/label", () => {
    expect(viz("pass")).toMatchObject({ glyph: "●", label: "Pass", color: "var(--pass)" });
    expect(viz("fail")).toMatchObject({ glyph: "✕", color: "var(--fail)" });
    expect(viz("unknown")).toMatchObject({ glyph: "○", color: "var(--unknown)" });
    expect(viz("working")).toMatchObject({ glyph: "◐", label: "Working", color: "var(--warn)" });
    expect(viz("pending")).toMatchObject({ glyph: "◐", label: "PR open", color: "var(--warn)" });
    expect(viz("suppressed")).toMatchObject({
      glyph: "⊘",
      label: "Suppressed",
      color: "var(--muted)",
    });
    // Not applicable (spec 018): neutral, and its glyph is neither a pass's nor a fail's.
    expect(viz("not_applicable")).toMatchObject({
      glyph: "–",
      label: "Not applicable",
      color: "var(--muted)",
    });
  });

  it("gives every finding status its own glyph and label", () => {
    const all = ["pass", "fail", "unknown", "working", "suppressed", "not_applicable"] as const;
    expect(new Set(all.map((s) => viz(s).glyph)).size).toBe(all.length);
    expect(new Set(all.map((s) => viz(s).label)).size).toBe(all.length);
  });
});

describe("hygColor thresholds (≥85 pass, ≥65 warn, else fail)", () => {
  it("classifies", () => {
    expect(hygColor(100)).toBe("var(--pass)");
    expect(hygColor(85)).toBe("var(--pass)");
    expect(hygColor(84)).toBe("var(--warn)");
    expect(hygColor(65)).toBe("var(--warn)");
    expect(hygColor(64)).toBe("var(--fail)");
    expect(hygColor(0)).toBe("var(--fail)");
  });
});

describe("ciViz", () => {
  it("colors CI states", () => {
    expect(ciViz("pass").color).toBe("var(--pass)");
    expect(ciViz("fail").color).toBe("var(--fail)");
    expect(ciViz("none")).toMatchObject({ glyph: "–", color: "var(--muted)" });
  });

  it("never tells pass from fail by color alone (spec 014)", () => {
    const glyphs = ["pass", "fail", "none"].map((s) => ciViz(s).glyph);
    expect(new Set(glyphs).size).toBe(3);
  });
});

describe("toneColor", () => {
  it("maps tones to tokens", () => {
    expect(toneColor("fail")).toBe("var(--fail)");
    expect(toneColor("warn")).toBe("var(--warn)");
    expect(toneColor("neutral")).toBe("var(--fg)");
  });
});

describe("explainable-score helpers (spec 004)", () => {
  it("never colours or formats a null score as a result", () => {
    expect(hygColor(null)).toBe("var(--muted)");
    expect(formatPct(null)).toBe("—");
    expect(formatPct(0)).toBe("0%");
  });

  it("labels each not-measured reason and each determination distinctly", () => {
    expect(unmeasuredLabel("all_suppressed")).toBe("every check suppressed");
    expect(unmeasuredLabel("no_repos")).toBe("no repos");
    expect(determinationLabel("verified_pass")).toBe("Verified pass");
    expect(determinationLabel("pending")).toBe("Fix PR open");
    expect(determinationLabel("remediated")).toBe("Simulated fix (demo)");
    expect(determinationLabel("unknown", "missing_permission")).toBe("Missing permission");
    expect(determinationLabel("unknown", "not_evaluated")).toBe("Not evaluated");
    expect(determinationLabel("not_applicable")).toBe("Not applicable");
    expect(determinationLabel("unknown", "applicability_undetermined")).toBe("Applicability undetermined");
    expect(determinationLabel("unknown", "override_without_subject")).toBe("Override: nothing to inspect");
    expect(unmeasuredLabel("none_applicable")).toBe("no scored check applies");
  });

  it("explains a score as numerator ÷ denominator with coverage", () => {
    const base = {
      enabled: 32, suppressed: 2, denominator: 30, numerator: 26, verified_pass: 25, remediated: 1,
      pending: 1, working: 0, fail: 2, unknown: 1, unknown_by_reason: {}, coverage_pct: 97,
      measured: true, unmeasured_reason: null, score_pct: 87, stale: false,
      preview: 0, preview_fail: 0, repo_accepted: [],
      not_applicable: 0, not_applicable_ids: [], applicability_overrides: [], preview_not_applicable: 0,
    };
    expect(scoreExplanation(base)).toBe("26 ÷ 30 scored · coverage 97% · 2 suppressed");
    // Preview checks (issue #263) are named, but never part of the fraction.
    expect(scoreExplanation({ ...base, preview: 1, preview_fail: 1 })).toBe(
      "26 ÷ 30 scored · coverage 97% · 2 suppressed · 1 preview, not scored",
    );
    expect(scoreExplanation({ ...base, repo_accepted: ["readme_badges"] })).toBe(
      "26 ÷ 30 scored · coverage 97% · 2 suppressed · 1 accepted for this repo",
    );
    // Checks that do not apply (spec 018) are named, and in neither side of the fraction.
    expect(
      scoreExplanation({ ...base, not_applicable: 2, not_applicable_ids: ["pinned_deps", "release_health"] }),
    ).toBe("26 ÷ 30 scored · coverage 97% · 2 suppressed · 2 not applicable");
    expect(scoreExplanation({ ...base, measured: false, unmeasured_reason: "nothing_determined", score_pct: null }))
      .toBe("Not measured: nothing could be determined");
  });
});
