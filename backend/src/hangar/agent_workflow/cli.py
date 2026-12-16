"""``hangar-fix`` command line (spec 010 contracts/cli.md).

Exit codes: 0 done; 1 the step ran and found failures (validation or verification); 2
configuration or environment error; 3 stopped for an operator decision; 4 refused by a rule;
5 Hangar returned an error.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio

from hangar.agent_workflow import git
from hangar.agent_workflow.classify import classify
from hangar.agent_workflow.evidence import assess, fetch_head
from hangar.agent_workflow.guards import Refused
from hangar.agent_workflow.hangar import HangarError, Tools
from hangar.agent_workflow.instructions import CLIENTS, install, render
from hangar.agent_workflow.models import FixDeclaration, Mode, PullRequest, Run
from hangar.agent_workflow.publish import (
    commit,
    declare,
    existing_review_work,
    export_patch,
    prepare,
    publish,
    record_pr,
    require_mode,
    review_branch,
)
from hangar.agent_workflow.report import build, markdown, to_json
from hangar.agent_workflow.resolve import Stop, resolve
from hangar.agent_workflow.state import RunStore, StateError, default_state_dir
from hangar.agent_workflow.validate import DEFAULT_TIMEOUT, any_failed, validate
from hangar.agent_workflow.verify import verify as verify_merged
from hangar.mcp.client import ConfigError


def _with_tools[T](fn: Callable[[Tools], Awaitable[T]]) -> T:
    async def body() -> T:
        tools = Tools.from_env()
        try:
            return await fn(tools)
        finally:
            await tools.aclose()

    return anyio.run(body)


def _checkout(args: argparse.Namespace) -> Path:
    try:
        return git.toplevel(Path(args.checkout).resolve())
    except git.GitError as exc:
        raise StateError(f"{args.checkout} is not a Git checkout.") from exc


def _store(args: argparse.Namespace) -> tuple[Path, RunStore]:
    repo = _checkout(args)
    state = Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()
    return repo, RunStore(state.resolve(), repo)


def _save_report(store: RunStore, run: Run) -> str:
    rep = build(run)
    text = markdown(rep)
    store.write("report.md", text)
    store.write("report.json", to_json(rep))
    return text


def _parse_covered(values: list[str]) -> dict[str, str]:
    covered = {}
    for v in values:
        check, sep, ref = v.partition("=")
        if not sep or not check or not ref:
            raise Stop(f"--covered expects CHECK=PR_URL, got '{v}'.")
        covered[check.strip()] = ref.strip()
    return covered


# ==================================================================== commands
def cmd_start(args: argparse.Namespace) -> int:
    repo, store = _store(args)
    prior = store.load() if store.exists() else None
    if prior and prior.worktree and Path(prior.worktree).is_dir():
        raise Refused(
            "run-in-progress",
            f"a previous run still has a worktree at {prior.worktree}. Publish or export it, "
            "then `hangar-fix cleanup`, before starting again.",
        )
    covered = _parse_covered(args.covered or [])
    mode = Mode(args.mode)

    async def body(tools: Tools) -> Run:
        verify_allowed = "hangar_verify_fix" in await tools.whoami_tools()
        res = await resolve(
            tools,
            repo,
            remote=args.remote,
            push_remote=args.push_remote,
            connection=args.connection,
        )
        r = res.result
        branch = review_branch(r["repo_id"])
        a = await assess(
            tools,
            repo,
            remote=res.remote,
            connection_id=r["connection_id"],
            repo_id=r["repo_id"],
            default_branch=r["default_branch"],
            verify_allowed=verify_allowed,
            page_size=args.page_size,
        )
        existing = existing_review_work(repo, res.push_remote, branch, a.head)
        work = None
        if existing is not None:
            url = prior.pr.url if prior and prior.pr and prior.pr.branch == branch else None
            ref = url or f"{res.push_remote}/{branch} (open review branch)"
            for c in existing[1]:
                covered.setdefault(c, ref)
            work = PullRequest(branch=branch, url=url)
        page = a.listing.page
        return Run(
            mode=mode,
            checkout=str(repo),
            remote=res.remote,
            push_remote=res.push_remote,
            connection_id=r["connection_id"],
            repo_id=r["repo_id"],
            connection_label=r["connection_label"],
            default_branch=r["default_branch"],
            simulated=bool(r["simulated"]),
            review_branch=branch,
            evaluation_id=a.listing.evaluation_id,
            observed_revision=page.get("observed_revision"),
            observed_revision_unavailable_reason=page.get("observed_revision_unavailable_reason"),
            remote_head=a.head,
            evidence=a.evidence,
            evidence_note=a.note,
            verify_allowed=verify_allowed,
            findings=a.listing.findings,
            plans=a.plans,
            classification=classify(
                a.listing.findings, a.plans, evidence=a.evidence, covered=covered
            ),
            baseline_failures=a.listing.failing,
            existing_work=work,
            tool_calls=list(tools.calls),
        )

    run = _with_tools(body)
    store.save(run)
    print(_save_report(store, run))
    if run.existing_work:
        print(
            f"Existing work: {run.existing_work.branch} is open"
            f"{f' as {run.existing_work.url}' if run.existing_work.url else ''}; its checks are "
            "reported as covered and no second PR will be opened."
        )
    return 0


def cmd_prepare(args: argparse.Namespace) -> int:
    repo, store = _store(args)
    run = store.load()
    require_mode(run, Mode.patch, Mode.pr, step="prepare")
    head = fetch_head(repo, run.remote, run.default_branch)
    wt = prepare(run, store, head)
    run.worktree = str(wt)
    store.save(run)
    print(f"worktree: {wt}\nbranch: {run.review_branch}\nbase: {run.remote_head}")
    return 0


def cmd_declare(args: argparse.Namespace) -> int:
    _, store = _store(args)
    run = store.load()
    data = json.loads(Path(args.file).read_text())
    decls = [FixDeclaration.model_validate(d) for d in data.get("fixes", [])]
    if not decls:
        raise Refused("empty", "the declaration file lists no fixes.")
    groups = declare(run, decls)
    run.declarations = decls
    store.save(run)
    for i, g in enumerate(groups, 1):
        print(f"{i}. {', '.join(g.checks)}: {', '.join(g.files)}")
    return 0


def cmd_commit(args: argparse.Namespace) -> int:
    _, store = _store(args)
    run = store.load()
    records = commit(run, args.contact or [])
    run.commits += records
    run.validation = []  # new commits need validating again
    store.save(run)
    _save_report(store, run)
    for rec in records:
        print(f"{rec.sha[:12]} {', '.join(rec.checks)}: {', '.join(rec.files)}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    _, store = _store(args)
    run = store.load()
    require_mode(run, Mode.patch, Mode.pr, step="validate")
    if not run.commits or not run.worktree:
        raise Refused("order", "commit the change before validating it.")
    run.validation = validate(Path(run.worktree), run.declarations, args.timeout)
    store.save(run)
    _save_report(store, run)
    for v in run.validation:
        print(f"{v.name} ({v.source}): {v.outcome.value}")
    return 1 if any_failed(run.validation) else 0


def cmd_publish(args: argparse.Namespace) -> int:
    _, store = _store(args)
    run = store.load()
    pr = publish(run, store)
    store.save(run)
    _save_report(store, run)
    print(
        f"pushed: {run.push_remote} {pr.branch}\n"
        f"base: {run.default_branch}\n"
        f"draft: {'yes' if pr.draft else 'no'}\n"
        f"title: {store.path('pr-title.txt')}\n"
        f"body: {store.path('pr-body.md')}\n"
        "Open ONE pull request from that branch with your own provider tool, then run "
        "`hangar-fix record-pr URL`."
    )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    _, store = _store(args)
    run = store.load()
    path = export_patch(run, store)
    run.patch_file = str(path)
    store.save(run)
    _save_report(store, run)
    print(f"patch: {path}")
    return 0


def cmd_record_pr(args: argparse.Namespace) -> int:
    _, store = _store(args)
    run = store.load()
    record_pr(run, args.url)
    store.save(run)
    print(_save_report(store, run))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    _, store = _store(args)
    rep = build(store.load())
    print(to_json(rep) if args.format == "json" else markdown(rep))
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    repo, store = _store(args)
    run = store.load()
    if run.worktree and Path(run.worktree).is_dir():
        if git.status_porcelain(Path(run.worktree)) and not args.force:
            raise Refused("dirty", "the worktree has uncommitted edits; pass --force to drop them.")
        git.run(repo, "worktree", "remove", "--force", run.worktree)
    git.run(repo, "worktree", "prune")
    run.worktree = None
    store.save(run)
    print(f"worktree removed; the branch {run.review_branch} is kept.")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    repo, store = _store(args)
    checks = list(dict.fromkeys(args.check))

    async def body(tools: Tools) -> Any:
        return await verify_merged(
            tools,
            repo,
            pr=args.pr,
            checks=checks,
            remote=args.remote,
            push_remote=args.push_remote,
            connection=args.connection,
        )

    rep = _with_tools(body)
    store.write_json("verify.json", rep.as_dict())
    print(rep.markdown())
    return 0 if rep.all_verified() else 1


def cmd_instructions(args: argparse.Namespace) -> int:
    if not args.install:
        print(render(args.client))
        return 0
    cwd_repo: Path | None
    try:
        cwd_repo = git.toplevel(Path.cwd())
    except git.GitError:
        cwd_repo = None
    path = install(
        args.client,
        Path(args.home).expanduser() if args.home else Path.home(),
        forbid_inside=cwd_repo,
    )
    print(f"installed: {path}")
    return 0


# ======================================================================= parser
def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hangar-fix", description=__doc__)
    p.add_argument("--checkout", default=".", help="the target checkout (default: cwd)")
    p.add_argument("--state-dir", default=None, help="where run files live (never the checkout)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("start", help="resolve, read every finding, classify, report")
    s.add_argument("--mode", required=True, choices=[m.value for m in Mode])
    s.add_argument("--remote")
    s.add_argument("--push-remote")
    s.add_argument("--connection")
    s.add_argument("--covered", action="append", metavar="CHECK=PR_URL")
    s.add_argument("--page-size", type=int, default=50)
    s.set_defaults(fn=cmd_start)

    sub.add_parser("prepare", help="isolated worktree on the review branch").set_defaults(
        fn=cmd_prepare
    )
    s = sub.add_parser("declare", help="declare the files each fix will change")
    s.add_argument("--file", required=True)
    s.set_defaults(fn=cmd_declare)
    s = sub.add_parser("commit", help="guard and commit the declared changes in order")
    s.add_argument("--contact", action="append", help="a contact the maintainer supplied")
    s.set_defaults(fn=cmd_commit)
    s = sub.add_parser("validate", help="run the project's own commands")
    s.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    s.set_defaults(fn=cmd_validate)
    sub.add_parser("publish", help="push the review branch and render the PR").set_defaults(
        fn=cmd_publish
    )
    sub.add_parser("export", help="write the change as a patch file").set_defaults(fn=cmd_export)
    s = sub.add_parser("record-pr", help="record the PR the agent opened")
    s.add_argument("url")
    s.set_defaults(fn=cmd_record_pr)
    s = sub.add_parser("report", help="print the current report")
    s.add_argument("--format", choices=["md", "json"], default="md")
    s.set_defaults(fn=cmd_report)
    s = sub.add_parser("cleanup", help="remove the worktree (the branch is kept)")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_cleanup)
    s = sub.add_parser("verify", help="verify merged fixes with a fresh Hangar read")
    s.add_argument("--pr", required=True)
    s.add_argument("--check", action="append", required=True)
    s.add_argument("--remote")
    s.add_argument("--push-remote")
    s.add_argument("--connection")
    s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("instructions", help="print or install the portable instructions")
    s.add_argument("--client", required=True, choices=sorted(CLIENTS))
    s.add_argument("--install", action="store_true")
    s.add_argument("--home", default=None)
    s.set_defaults(fn=cmd_instructions)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    fn: Callable[[argparse.Namespace], int] = args.fn
    try:
        return fn(args)
    except Stop as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        for c in exc.candidates:
            print(f"  candidate: {json.dumps(c, sort_keys=True)}", file=sys.stderr)
        return 3
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except HangarError as exc:
        print(f"hangar: {exc}", file=sys.stderr)
        return 5
    except (ConfigError, StateError, git.GitError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
