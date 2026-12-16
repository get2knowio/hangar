"""Isolated review branch, ordered commits, publication gates (spec 010 FR-003, FR-014, FR-016,
FR-017, research D3–D5, D8).

The user's checkout is never modified: edits happen in a linked worktree in the state directory
on ``hangar-fix/<repo_id>``. Publication pushes that one branch without force and refuses the
default branch, failed validation, a dirty tree, an empty change, and a review branch that is
already open (no duplicate PR). The PR itself is opened by the agent's own provider tool.
"""

from __future__ import annotations

import json
from pathlib import Path
from string import Template

from hangar.agent_workflow import git
from hangar.agent_workflow.guards import Group, Refused, check_changes, order_groups
from hangar.agent_workflow.models import (
    CommitRecord,
    FixDeclaration,
    Mode,
    PullRequest,
    Run,
    ValidationOutcome,
)
from hangar.agent_workflow.report import build, cell, quote, validation_summary
from hangar.agent_workflow.state import RunStore
from hangar.agent_workflow.validate import any_failed, incomplete

BRANCH_PREFIX = "hangar-fix/"
TEMPLATE = Path(__file__).with_name("pr_template.md")


def review_branch(repo_id: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in repo_id).strip(".-")
    return BRANCH_PREFIX + (safe or "repo")


def require_mode(run: Run, *allowed: Mode, step: str) -> None:
    if run.mode not in allowed:
        raise Refused(
            "mode",
            f"`{step}` is not allowed in {run.mode.value} mode (allowed: "
            f"{', '.join(m.value for m in allowed)}). Start a new run with the mode you want.",
        )


# ================================================================== existing work
def existing_review_work(
    repo: Path, push_remote: str, branch: str, default_head: str
) -> tuple[str, list[str]] | None:
    """(branch sha, checks it covers) when the review branch is open on the push remote.

    A review branch already merged into the default branch is finished work, not open work.
    """
    heads = git.remote_heads(repo, push_remote)
    sha = heads.get(branch)
    if sha is None:
        return None
    git.run(
        repo,
        "fetch",
        "--quiet",
        "--no-tags",
        push_remote,
        f"+refs/heads/{branch}:refs/remotes/{push_remote}/{branch}",
    )
    if git.is_ancestor(repo, sha, default_head):
        return None
    return sha, trailer_checks(repo, f"{default_head}..{sha}")


def trailer_values(repo: Path, rev_range: str, key: str) -> list[str]:
    out = git.run(
        repo,
        "log",
        f"--format=%(trailers:key={key},valueonly,separator=%x2C)",
        rev_range,
        check=False,
    )
    values: list[str] = []
    for line in out.splitlines():
        for v in line.split(","):
            v = v.strip()
            if v and v not in values:
                values.append(v)
    return values


def trailer_checks(repo: Path, rev_range: str) -> list[str]:
    return trailer_values(repo, rev_range, "Hangar-Check")


# ========================================================================= prepare
def prepare(run: Run, store: RunStore, current_head: str) -> Path:
    require_mode(run, Mode.patch, Mode.pr, step="prepare")
    if run.worktree and Path(run.worktree).is_dir():
        return Path(run.worktree)
    if current_head != run.remote_head:
        raise Refused(
            "evidence-moved",
            f"the remote default branch moved from {run.remote_head[:12]} to "
            f"{current_head[:12]} since the assessment; start again so the evidence matches.",
        )
    if run.existing_work is not None:
        raise Refused(
            "duplicate",
            f"the review branch {run.existing_work.branch} is already open"
            f"{f' as {run.existing_work.url}' if run.existing_work.url else ''}; get it reviewed "
            "and merged (or closed) before preparing another change.",
        )
    if not any(
        c.cls.value == "locally_fixable" or c.claimable_with_evidence for c in run.classification
    ):
        raise Refused(
            "no-safe-change", "no finding can be fixed in the repository; the assessment stands."
        )
    repo = Path(run.checkout)
    local = git.rev(repo, f"refs/heads/{run.review_branch}")
    if local is not None and not git.is_ancestor(repo, local, run.remote_head):
        raise Refused(
            "local-branch",
            f"a local branch {run.review_branch} already holds unpublished commits (an earlier "
            "patch). Publish or export it, or delete it, before preparing another change.",
        )
    store.root.mkdir(parents=True, exist_ok=True)
    git.run(repo, "worktree", "prune")
    git.run(
        repo,
        "worktree",
        "add",
        "--quiet",
        "-B",
        run.review_branch,
        str(store.worktree),
        run.remote_head,
    )
    return store.worktree


def declare(run: Run, decls: list[FixDeclaration]) -> list[Group]:
    from hangar.agent_workflow.guards import check_declarations

    require_mode(run, Mode.patch, Mode.pr, step="declare")
    if not run.worktree:
        raise Refused("order", "run `hangar-fix prepare` first.")
    return check_declarations(decls, run.classification, Path(run.worktree))


# ========================================================================== commit
def commit(run: Run, contacts: list[str]) -> list[CommitRecord]:
    require_mode(run, Mode.patch, Mode.pr, step="commit")
    if not run.worktree or not run.declarations:
        raise Refused("order", "run `hangar-fix prepare` and `hangar-fix declare` first.")
    if run.pr is not None:
        raise Refused("published", "the review branch is already pushed; start a new run.")
    wt = Path(run.worktree)
    groups = order_groups(run.declarations)
    base = git.run(wt, "rev-parse", "HEAD").strip()
    check_changes(wt, base, groups, allowed_contacts=contacts)
    git.run(wt, "reset", "--quiet")  # unstage; each group stages exactly its own files
    records: list[CommitRecord] = []
    for g in groups:
        git.run(wt, "add", "-A", "--", *g.files)
        staged = git.run(wt, "diff", "--cached", "--name-only").split()
        if not staged:
            continue
        title = "fix(hangar): " + ", ".join(g.checks)
        body = "\n".join(g.summaries)
        trailers = [f"Hangar-Check: {c}" for c in g.checks]
        trailers += [
            f"Hangar-Repo: {run.connection_id}/{run.repo_id}",
            f"Hangar-Baseline: {','.join(run.baseline_failures) or '-'}",
        ]
        message = "\n\n".join(p for p in (title, body, "\n".join(trailers)) if p) + "\n"
        git.run(wt, "commit", "--quiet", "--no-verify", "-F", "-", input_text=message)
        sha = git.run(wt, "rev-parse", "HEAD").strip()
        records.append(CommitRecord(sha=sha, checks=g.checks, files=staged))
    if not records:
        raise Refused("nothing-changed", "no declared file changed; nothing to commit.")
    return records


# ========================================================================= publish
def publish(run: Run, store: RunStore) -> PullRequest:
    require_mode(run, Mode.pr, step="publish")
    if not run.commits:
        raise Refused("empty", "nothing is committed; the workflow never opens an empty PR.")
    if not run.validation:
        raise Refused("unvalidated", "run `hangar-fix validate` before publishing.")
    if any_failed(run.validation):
        failed = [v.name for v in run.validation if v.outcome is ValidationOutcome.failed]
        raise Refused(
            "validation-failed",
            f"validation failed ({', '.join(failed)}); unverified changes stay out of a PR. "
            "The change remains on the local review branch.",
        )
    if run.review_branch == run.default_branch or not run.review_branch.startswith(BRANCH_PREFIX):
        raise Refused("default-branch", "the workflow never pushes to the default branch.")
    wt = Path(run.worktree or "")
    if git.status_porcelain(wt, untracked=False):
        raise Refused("dirty", "the worktree has uncommitted changes; commit and validate again.")
    head = git.run(wt, "rev-parse", "HEAD").strip()
    if head != run.commits[-1].sha:
        raise Refused("unvalidated", "the branch changed after validation; validate again.")
    repo = Path(run.checkout)
    if existing_review_work(repo, run.push_remote, run.review_branch, run.remote_head):
        raise Refused(
            "duplicate",
            f"{run.review_branch} already exists on '{run.push_remote}' and is not merged; the "
            "workflow does not open a second PR.",
        )
    ref = f"refs/heads/{run.review_branch}"
    git.run(wt, "push", "--quiet", "--porcelain", run.push_remote, f"{ref}:{ref}")
    pr = PullRequest(branch=run.review_branch, draft=incomplete(run.validation))
    run.pr = pr
    store.write("pr-title.txt", pr_title(run) + "\n")
    store.write("pr-body.md", pr_body(run))
    return pr


def export_patch(run: Run, store: RunStore) -> Path:
    require_mode(run, Mode.patch, Mode.pr, step="export")
    if not run.commits or not run.worktree:
        raise Refused("empty", "nothing is committed; there is no patch to export.")
    patch = git.run(Path(run.worktree), "format-patch", "--stdout", f"{run.remote_head}..HEAD")
    return store.write(f"{run.review_branch.replace('/', '_')}.patch", patch)


def record_pr(run: Run, url: str) -> None:
    require_mode(run, Mode.pr, step="record-pr")
    if run.pr is None:
        raise Refused("order", "publish the review branch before recording a PR.")
    if not (url.startswith("https://") or url.startswith("http://")) or any(
        ch.isspace() for ch in url
    ):
        raise Refused("url", "the PR reference must be an http(s) URL.")
    run.pr.url = url


# ======================================================================= rendering
def committed_checks(run: Run) -> list[str]:
    return [c for rec in run.commits for c in rec.checks]


def pr_title(run: Run) -> str:
    checks = committed_checks(run)
    shown = ", ".join(checks[:4]) + (f" (+{len(checks) - 4})" if len(checks) > 4 else "")
    return f"fix: address Hangar findings in {run.repo_id} ({shown})"


def marker(run: Run) -> dict[str, object]:
    return {
        "v": 1,
        "connection_id": run.connection_id,
        "repo_id": run.repo_id,
        "branch": run.review_branch,
        "base_revision": run.remote_head,
        "evaluation_id": run.evaluation_id,
        "checks": committed_checks(run),
        "baseline_failures": run.baseline_failures,
    }


def pr_body(run: Run) -> str:
    report = build(run)
    by_id = {r.check_id: r for r in report.rows}
    files = {c: rec.files for rec in run.commits for c in rec.checks}
    fixed = [
        f"| `{c}` | {cell(by_id[c].evidence)} | {cell(', '.join(files[c]))} | "
        f"{cell(validation_summary(run.validation))} |"
        for c in committed_checks(run)
        if c in by_id
    ]
    deferred = []
    for r in report.rows:
        if r.check_id in files:
            continue
        reason = r.reason + (
            f" Repository says: {quote(r.untrusted_note)}" if r.untrusted_note else ""
        )
        deferred.append(
            f"| `{r.check_id}` | {r.cls.value} | {cell(reason)} | {cell(r.next_action)} |"
        )
    validation = "\n".join(
        f"- `{v.name}` ({v.source}): **{v.outcome.value}**"
        + (f" — {cell(v.detail.splitlines()[0])}" if v.detail else "")
        for v in run.validation
    )
    draft_note = (
        "> **Draft:** the project declares no test command that passed here, so this change is "
        "not verified enough to be ready for review."
        if run.pr and run.pr.draft
        else ""
    )
    data = json.dumps(marker(run), separators=(",", ":")).replace("--", "\\u002d\\u002d")
    return Template(TEMPLATE.read_text()).substitute(
        summary=report.summary,
        fixed_rows="\n".join(fixed) or "| — | | | |",
        validation=validation or "- not run",
        draft_note=draft_note,
        deferred_rows="\n".join(deferred) or "| — | | | |",
        verify_args=" ".join(f"--check {c}" for c in committed_checks(run)),
        marker=data,
    )
