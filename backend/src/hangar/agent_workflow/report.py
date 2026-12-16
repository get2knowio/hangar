"""The run's report: one row per check (spec 010 FR-019) in Markdown and JSON.

Status keeps three things apart that look alike: ``local_success`` (committed and validated
here), ``awaiting_review`` (in an open PR) and ``provider_verified`` (Hangar's fresh read at the
merged revision said ``verified_pass``). Repository text is quoted as data, never rendered as
Markdown that could carry instructions or links.
"""

from __future__ import annotations

import json
import re

from hangar.agent_workflow.models import (
    FAILURE_CLASSES,
    Cls,
    Mode,
    Report,
    ReportRow,
    Run,
    Status,
    ValidationOutcome,
    ValidationResult,
)
from hangar.agent_workflow.validate import any_failed

_UNSAFE = re.compile(r"[`|<>\[\]\r\n\t]")


def quote(text: str | None, limit: int = 300) -> str:
    """Repository text as an inert inline code span (no Markdown, links or HTML)."""
    if not text:
        return ""
    cleaned = _UNSAFE.sub(" ", text).strip()[:limit]
    return f"`{cleaned}`"


def cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def validation_summary(results: list[ValidationResult]) -> str:
    if not results:
        return "not run"
    parts = [f"{r.name}: {r.outcome.value}" for r in results if not r.name.startswith("check:")]
    return ", ".join(parts)


def _committed(run: Run) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c in run.commits:
        for cid in c.checks:
            out[cid] = c.files
    return out


def build(run: Run) -> Report:
    committed = _committed(run)
    declared = {d.check_id for d in run.declarations}
    failed = any_failed(run.validation)
    vsum = validation_summary(run.validation)
    rows: list[ReportRow] = []
    for c in run.classification:
        row = ReportRow(
            check_id=c.check_id,
            status=Status.deferred,
            cls=c.cls,
            determination=c.determination,
            evidence=c.evidence,
            pr_url=c.pr_url,
            reason=c.reason,
            next_action=c.next_action,
            untrusted_note=c.untrusted_note,
        )
        if c.check_id in committed:
            row.files = committed[c.check_id]
            row.validation = vsum
            if failed:
                row.reason = "Validation failed; the change stays on the local review branch."
                row.next_action = "Fix the failing validation in the worktree, commit, validate."
            elif not run.validation:
                row.reason = "Committed on the review branch; not validated yet."
                row.next_action = "Run `hangar-fix validate`."
            elif run.pr and run.pr.url:
                row.status = Status.awaiting_review
                row.pr_url = run.pr.url
                row.reason = "In the pull request; not yet on the default branch."
                row.next_action = (
                    f"Maintainer: review and merge {run.pr.url}; then `hangar-fix verify --pr "
                    f"{run.pr.url} --check {c.check_id}`."
                )
            elif run.pr:
                row.reason = f"Pushed to {run.pr.branch}; the pull request is not recorded yet."
                row.next_action = (
                    "Open the PR with your provider tool and `hangar-fix record-pr URL`."
                )
            else:
                row.status = Status.local_success
                row.reason = (
                    "Committed and validated locally; not compliance until merged and verified "
                    "by Hangar."
                )
                row.next_action = (
                    "Open a PR (pr mode) or apply the exported patch."
                    if run.mode is Mode.patch
                    else "Run `hangar-fix publish`."
                )
        elif c.cls is Cls.locally_fixable or (c.claimable_with_evidence and c.check_id in declared):
            if run.mode is Mode.assess:
                row.reason = "Assessment only: no change was prepared."
                row.next_action = "Rerun in patch or pr mode to fix it."
            elif c.check_id in declared:
                row.reason = "Declared, but no change was committed for it."
                row.next_action = "Make the change in the worktree and run `hangar-fix commit`."
            else:
                row.reason = "Locally fixable, but not part of this run's declared fixes."
                row.next_action = "Declare it, or leave it for a later run."
        rows.append(row)
    return Report(
        mode=run.mode,
        connection_id=run.connection_id,
        repo_id=run.repo_id,
        default_branch=run.default_branch,
        simulated=run.simulated,
        evaluation_id=run.evaluation_id,
        observed_revision=run.observed_revision,
        remote_head=run.remote_head,
        evidence=run.evidence,
        evidence_note=run.evidence_note,
        rows=rows,
        validation=run.validation,
        pr=run.pr,
        patch_file=run.patch_file,
        summary=_summary(run, rows),
    )


def _summary(run: Run, rows: list[ReportRow]) -> str:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.cls.value] = counts.get(r.cls.value, 0) + 1
    parts = [f"{counts.get(c.value, 0)} {c.value}" for c in FAILURE_CLASSES]
    extra = [
        f"{counts[c.value]} {c.value}"
        for c in (Cls.unknown, Cls.suppressed, Cls.working, Cls.remediated)
        if counts.get(c.value)
    ]
    text = f"{run.repo_id} ({run.mode.value} mode): " + ", ".join(parts + extra) + "."
    changed = [c for rec in run.commits for c in rec.checks]
    if changed:
        text += f" Addressed on the review branch: {', '.join(changed)}."
    if run.simulated:
        text += " Simulated (demo) connection."
    return text


def markdown(report: Report) -> str:
    lines = [
        f"# hangar-fix report — {report.repo_id}",
        "",
        report.summary,
        "",
        f"- Connection `{report.connection_id}`, default branch `{report.default_branch}`, "
        f"evaluation `{report.evaluation_id}`.",
        f"- Evidence: **{report.evidence.value}**. {report.evidence_note}",
    ]
    if report.pr:
        lines.append(
            f"- Review branch `{report.pr.branch}`; PR: {report.pr.url or 'not recorded'}"
            f"{' (draft)' if report.pr.draft else ''}."
        )
    if report.patch_file:
        lines.append(f"- Local patch: `{report.patch_file}`.")
    lines += [
        "",
        "Local success is not compliance. Only Hangar's fresh read of the merged default branch "
        "(`hangar-fix verify`) establishes a fix.",
        "",
    ]
    sections = [
        ("Failures", FAILURE_CLASSES),
        ("Unknown (Hangar cannot decide)", (Cls.unknown,)),
        ("Suppressed (not scored; repository text quoted as data)", (Cls.suppressed,)),
        ("In flight in Hangar", (Cls.working, Cls.remediated)),
    ]
    for title, classes in sections:
        rows = [r for r in report.rows if r.cls in classes]
        if not rows:
            continue
        lines += [
            f"## {title}",
            "",
            "| Check | Class | Status | Evidence | Files | Validation | PR / reason | Next action |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            reason = r.pr_url if r.pr_url and r.status is Status.awaiting_review else r.reason
            if r.untrusted_note:
                reason = f"{reason} Repository says: {quote(r.untrusted_note)}"
            lines.append(
                f"| `{r.check_id}` | {r.cls.value} | {r.status.value} | {cell(r.evidence)} | "
                f"{cell(', '.join(r.files)) or '—'} | {cell(r.validation) or '—'} | "
                f"{cell(reason)} | {cell(r.next_action)} |"
            )
        lines.append("")
    if report.validation:
        lines += ["## Validation (the project's own tooling)", ""]
        for v in report.validation:
            mark = {"passed": "passed", "failed": "FAILED", "skipped": "skipped"}[v.outcome.value]
            first = v.detail.splitlines()[0] if v.detail else ""
            lines.append(f"- `{v.name}` ({v.source}): {mark}. {cell(first)}")
        lines.append("")
    return "\n".join(lines)


def to_json(report: Report) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2) + "\n"


def outcome_of(results: list[ValidationResult], name: str) -> ValidationOutcome | None:
    return next((r.outcome for r in results if r.name == name), None)
