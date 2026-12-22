#!/usr/bin/env python3
"""Operator-journey rehearsal against the REAL image and a disposable REAL Gitea fleet (spec 017).

    python3 scripts/release/operator_rehearsal.py --image hangar:rehearsal \\
        --platform linux/amd64 --report-dir operator-report

Requires Docker. Standard library only. Starts, on one private Docker network created for the run,
a Gitea server (``gitea/gitea:1.24.6``) and the Hangar image under test in forward-auth mode, both
published on 127.0.0.1 only, and removes the network, both containers and their data at the end.

The fleet belongs to the run: one organization with three repositories, an operator account (the
identity Hangar's connection token belongs to) and a reviewer account (an administrator that
merges). Nothing reaches a provider outside the runner, and the run is authorized to write to
everything it touches because it created it.

Steps (contract: specs/017-go-no-go-rehearsal/contracts/operator-rehearsal.md): setup,
protected-access, scoped-sync, score-explanation, stale-data-recovery, reviewed-pr, verified-pass,
audit-review, artifacts-secret-free. Exit 0 only when every step passes. Writes
``operator-rehearsal.json`` and ``operator-rehearsal.md`` and both containers' logs to
--report-dir. Generated secrets are passed through env files or request bodies and never written to
a report; the last step scans every file under --report-dir for them.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

GITEA_IMAGE = "gitea/gitea:1.24.6"
GITEA_VERSION = "1.24.6"
ORG = "rehearsal-fleet"
REPOS = ("api", "web", "docs")
SELECTED = ("api", "web")
OPERATOR = "rehearsal-operator"  # Hangar's forward-auth identity AND the Gitea token's owner
REVIEWER = "rehearsal-reviewer"  # the Gitea administrator that provisions and merges
CHECK = "license"
REPO = "api"
STALE_AFTER = 20
HEALTH_TIMEOUT = 150
POLL_TIMEOUT = 90
STEPS = (
    "setup",
    "protected-access",
    "scoped-sync",
    "score-explanation",
    "stale-data-recovery",
    "reviewed-pr",
    "verified-pass",
    "audit-review",
    "artifacts-secret-free",
)
# Statuses a repo-detail check may carry, and the score field each one counts toward.
_STATUS_FIELD = {"pass": "verified_pass", "fail": "fail", "unknown": "unknown"}


class StepFailed(AssertionError):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise StepFailed(message)


def utc() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------------------
# Pure assertions (unit-tested in backend/tests/unit/test_operator_rehearsal.py)
# --------------------------------------------------------------------------------------


def checks_of(detail: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """{check id: check} from a repo-detail response; a check listed twice is an error."""
    out: dict[str, dict[str, Any]] = {}
    for group in detail.get("check_groups", []):
        for item in group.get("checks", []):
            check(item["id"] not in out, f"check {item['id']} is listed twice")
            out[item["id"]] = item
    return out


def score_reconciles(detail: Mapping[str, Any]) -> list[str]:
    """Problems with how the score explains itself; empty when its counts add up and the
    per-check statuses reproduce them (spec 004).

    A repo-detail lists two kinds of check (issue #263): SCORED ones (``scored: true`` — the
    policy's enabled checks plus any preview check this repo accepted), which make up the
    numerator and denominator, and PREVIEW ones (``scored: false``), which are shown and
    counted apart in ``score.preview`` / ``score.preview_fail`` and in neither figure. Both
    sets must reproduce their counts, and each check's ``policy_state`` / ``accepted_scope``
    must agree with which set it is in.

    A check that does not apply to the repository (spec 018, ``status: not_applicable``) is in
    neither figure either: the scored ones number ``score.not_applicable`` and are exactly
    ``score.not_applicable_ids``, the preview ones number ``score.preview_not_applicable``, and
    the scored checks an operator override decided are exactly ``score.applicability_overrides``.
    """
    score = detail.get("score") or {}
    problems: list[str] = []
    try:
        enabled, suppressed = int(score["enabled"]), int(score["suppressed"])
        denominator, numerator = int(score["denominator"]), int(score["numerator"])
        verified, remediated = int(score["verified_pass"]), int(score["remediated"])
        fail, unknown = int(score["fail"]), int(score["unknown"])
        pending, working = int(score["pending"]), int(score["working"])
        preview, preview_fail = int(score["preview"]), int(score["preview_fail"])
        repo_accepted = {str(c) for c in score["repo_accepted"]}
        not_applicable = int(score["not_applicable"])
        not_applicable_ids = [str(c) for c in score["not_applicable_ids"]]
        overridden = {str(c) for c in score["applicability_overrides"]}
        preview_na = int(score["preview_not_applicable"])
    except (KeyError, TypeError, ValueError) as exc:
        return [f"score is missing a count: {exc}"]
    if denominator != enabled - suppressed - not_applicable:
        problems.append(
            f"denominator {denominator} != enabled {enabled} - suppressed {suppressed} "
            f"- not_applicable {not_applicable}"
        )
    if len(not_applicable_ids) != not_applicable:
        problems.append(
            f"not_applicable_ids {not_applicable_ids} do not number not_applicable {not_applicable}"
        )
    if numerator != verified + remediated:
        problems.append(
            f"numerator {numerator} != verified_pass {verified} + remediated {remediated}"
        )
    if numerator + fail + unknown + pending + working != denominator:
        problems.append(
            f"numerator {numerator} + fail {fail} + unknown {unknown} + pending {pending} "
            f"+ working {working} != denominator {denominator}"
        )
    by_reason = score.get("unknown_by_reason") or {}
    if sum(int(v) for v in by_reason.values()) != unknown:
        problems.append(f"unknown_by_reason {by_reason} does not sum to unknown {unknown}")
    try:
        items = checks_of(detail)
    except StepFailed as exc:
        return [*problems, str(exc)]
    scored: dict[str, dict[str, Any]] = {}
    previewed: dict[str, dict[str, Any]] = {}
    for cid, item in items.items():
        flag = item.get("scored")
        if not isinstance(flag, bool):
            problems.append(f"check {cid} does not say whether it is scored: {flag!r}")
            continue
        (scored if flag else previewed)[cid] = item
        state, scope = item.get("policy_state"), item.get("accepted_scope")
        if flag and not (state == "enabled" or (state == "preview" and scope == "repo")):
            problems.append(
                f"check {cid} is scored with policy_state {state!r} and accepted_scope {scope!r}"
            )
        if not flag and (state != "preview" or scope is not None):
            problems.append(
                f"check {cid} is unscored with policy_state {state!r} and accepted_scope {scope!r}"
            )
    accepted_here = {cid for cid, i in items.items() if i.get("accepted_scope") == "repo"}
    if accepted_here != repo_accepted:
        problems.append(
            f"checks accepted at repo scope {sorted(accepted_here)} != the score's "
            f"repo_accepted {sorted(repo_accepted)}"
        )
    counted = {"verified_pass": 0, "fail": 0, "unknown": 0}
    excluded: list[str] = []
    operator: set[str] = set()
    for cid, item in scored.items():
        if item.get("suppressed_reason"):
            continue
        if ((item.get("applicability") or {}).get("source")) == "operator":
            operator.add(cid)
        if item.get("status") == "not_applicable":
            excluded.append(cid)
            continue
        field = _STATUS_FIELD.get(str(item.get("status")))
        if field:
            counted[field] += 1
    for field, n in counted.items():
        want = verified if field == "verified_pass" else int(score[field])
        if n != want:
            problems.append(f"{n} checks show {field}, the score says {want}")
    if sorted(excluded) != sorted(not_applicable_ids):
        problems.append(
            f"checks shown not applicable {sorted(excluded)} != the score's not_applicable_ids "
            f"{sorted(not_applicable_ids)}"
        )
    if operator != overridden:
        problems.append(
            f"checks decided by an operator override {sorted(operator)} != the score's "
            f"applicability_overrides {sorted(overridden)}"
        )
    listed = (
        len(scored) - sum(1 for i in scored.values() if i.get("suppressed_reason")) - len(excluded)
    )
    if listed != denominator:
        problems.append(f"{listed} scored checks listed for a denominator of {denominator}")
    previewed_na = sum(1 for i in previewed.values() if i.get("status") == "not_applicable")
    if previewed_na != preview_na:
        problems.append(
            f"{previewed_na} preview checks show not_applicable, the score says {preview_na}"
        )
    if len(previewed) - previewed_na != preview:
        problems.append(
            f"{len(previewed) - previewed_na} preview checks listed, the score says {preview}"
        )
    failing = sum(1 for i in previewed.values() if i.get("status") == "fail")
    if failing != preview_fail:
        problems.append(f"{failing} preview checks show fail, the score says {preview_fail}")
    return problems


def pr_matches_preview(
    preview: Mapping[str, Any], pr: Mapping[str, Any], content: str | None
) -> list[str]:
    """What a reviewer confirms before merging: the PR is the change that was previewed."""
    problems = []
    if pr.get("head", {}).get("ref") != preview.get("branch"):
        problems.append(
            f"head {pr.get('head', {}).get('ref')!r} != preview {preview.get('branch')!r}"
        )
    if pr.get("base", {}).get("ref") != preview.get("base_branch"):
        problems.append(f"base {pr.get('base', {}).get('ref')!r} != {preview.get('base_branch')!r}")
    if content != preview.get("content"):
        problems.append(f"{preview.get('path')} on the PR branch differs from the preview")
    if pr.get("state") != "open":
        problems.append(f"PR state {pr.get('state')!r}, expected open")
    return problems


EXPECTED_AUDIT = ("verified", "pr_merged", "pr_open", "pr_opened")  # newest first


def review_audit(
    entries: Sequence[Mapping[str, Any]],
    repo: str,
    check_id: str,
    actor: str,
    pr_url: str,
) -> list[str]:
    """The audit holds exactly one entry per action taken on (repo, check), newest first,
    each attributed to the operator and naming the PR."""
    mine = [e for e in entries if e.get("repo_id") == repo and e.get("check_id") == check_id]
    outcomes = tuple(str(e.get("outcome")) for e in mine)
    problems = []
    if outcomes != EXPECTED_AUDIT:
        problems.append(f"audit outcomes {outcomes}, expected {EXPECTED_AUDIT}")
    for e in mine:
        if e.get("actor") != actor:
            problems.append(f"{e.get('outcome')} attributed to {e.get('actor')!r}, not {actor!r}")
        if e.get("pr_url") != pr_url:
            problems.append(f"{e.get('outcome')} names {e.get('pr_url')!r}, not {pr_url!r}")
    return problems


def leaked(files: Iterable[Path], values: Iterable[str]) -> list[str]:
    """Files that contain any of the generated secrets."""
    needles = [v.encode() for v in values if v]
    return [str(f) for f in files if f.is_file() and any(n in f.read_bytes() for n in needles)]


# --------------------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------------------


def http(
    method: str,
    url: str,
    body: Any = None,
    headers: Mapping[str, str] | None = None,
    timeout: int = 60,
) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", **(dict(headers) if headers else {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (loopback only)
            raw = res.read()
            status = res.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    try:
        return status, (json.loads(raw) if raw else None)
    except ValueError:
        return status, raw.decode("utf-8", "replace")


def merge_not_ready(status: int, body: Any) -> bool:
    """Gitea answers 405 "Please try again later" while it is still computing whether a
    fresh pull request can merge. That is a race to wait out, not a refusal; any other
    answer — including a 405 for any other reason — is final."""
    message = body.get("message", "") if isinstance(body, dict) else str(body or "")
    return status == 405 and "try again later" in message.lower()


def poll(what: str, probe: Callable[[], Any], timeout: float = POLL_TIMEOUT) -> Any:
    """Call ``probe`` until it returns a truthy value; bounded, never waits forever."""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = probe()
        except (urllib.error.URLError, ConnectionError, OSError) as exc:
            last = exc
        else:
            if last:
                return last
        time.sleep(0.5)
    raise StepFailed(f"timed out after {timeout:.0f}s waiting for {what} (last: {last!r})"[:600])


# --------------------------------------------------------------------------------------
# The stack: Hangar + Gitea
# --------------------------------------------------------------------------------------


class Stack(Protocol):
    hangar_url: str  # as the rehearsal reaches Hangar
    gitea_url: str  # as the rehearsal reaches Gitea
    gitea_for_hangar: str  # as Hangar reaches Gitea (the connection's base URL)
    gitea_version: str

    def start(self, hangar_env: Mapping[str, str], gitea_admin: tuple[str, str]) -> None: ...
    def stop_provider(self) -> None: ...
    def start_provider(self) -> None: ...
    def save_logs(self, report: Path) -> None: ...
    def cleanup(self) -> None: ...


class DockerStack:
    """A private network, one Gitea and one Hangar container, all removed by ``cleanup``."""

    def __init__(self, image: str, platform: str, port: int, gitea_port: int) -> None:
        self.image = image
        self.platform = platform
        self.run_id = f"{os.getpid()}-{int(time.time())}"
        self.network = f"hangar-gng-{self.run_id}"
        self.gitea = f"gitea-gng-{self.run_id}"
        self.hangar = f"hangar-gng-{self.run_id}"
        self.hangar_url = f"http://127.0.0.1:{port}"
        self.gitea_url = f"http://127.0.0.1:{gitea_port}"
        self.gitea_for_hangar = f"http://{self.gitea}:3000"
        self.gitea_version = ""
        self.port = port
        self.gitea_port = gitea_port
        self.created: list[tuple[str, str]] = []

    def docker(
        self,
        *args: str,
        check_rc: bool = True,
        timeout: int = 600,
        env: Mapping[str, str] | None = None,
    ) -> str:
        proc = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, **env} if env else None,
        )
        if check_rc and proc.returncode != 0:
            raise StepFailed(
                f"docker {args[0]} failed ({proc.returncode}): {proc.stderr.strip()[-600:]}"
            )
        return proc.stdout.strip()

    def _ensure(self, image: str, platform: str | None) -> None:
        inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
        if inspect.returncode != 0:
            self.docker("pull", *(["--platform", platform] if platform else []), image)

    def start(self, hangar_env: Mapping[str, str], gitea_admin: tuple[str, str]) -> None:
        self._ensure(GITEA_IMAGE, self.platform)
        self._ensure(self.image, self.platform)
        self.docker("network", "create", self.network)
        self.created.append(("network", self.network))
        self.docker(
            "run", "-d", "--name", self.gitea, "--network", self.network,
            "-p", f"127.0.0.1:{self.gitea_port}:3000",
            "-e", "GITEA__security__INSTALL_LOCK=true",
            "-e", "GITEA__database__DB_TYPE=sqlite3",
            "-e", f"GITEA__server__ROOT_URL={self.gitea_for_hangar}/",
            "-e", "GITEA__service__DISABLE_REGISTRATION=true",
            GITEA_IMAGE,
        )  # fmt: skip
        self.created.append(("container", self.gitea))
        self.wait_gitea()
        user, password = gitea_admin
        self.docker(
            "exec", "-u", "git", self.gitea, "gitea", "admin", "user", "create", "--admin",
            "--username", user, "--password", password, "--email", f"{user}@example.invalid",
            "--must-change-password=false",
        )  # fmt: skip
        # ``-e NAME`` with no value makes the docker client copy NAME from its own
        # environment, so the rehearsal's secrets reach the container without ever
        # being written to disk or appearing on a command line.
        names = [arg for name in hangar_env for arg in ("-e", name)]
        self.docker(
            "run", "-d", "--name", self.hangar, "--network", self.network,
            "--platform", self.platform, "-p", f"127.0.0.1:{self.port}:8000",
            *names, self.image,
            env=hangar_env,
        )  # fmt: skip
        self.created.append(("container", self.hangar))
        self.wait_hangar()

    def wait_gitea(self) -> None:
        def ready() -> str | None:
            status, body = http("GET", f"{self.gitea_url}/api/v1/version", timeout=5)
            return str(body.get("version")) if status == 200 and isinstance(body, dict) else None

        self.gitea_version = poll("Gitea to answer", ready, HEALTH_TIMEOUT)

    def wait_hangar(self) -> None:
        def healthy() -> bool:
            running = self.docker(
                "inspect", "-f", "{{.State.Running}}", self.hangar, check_rc=False
            )
            check(running == "true", f"Hangar exited:\n{self.logs(self.hangar)[-1500:]}")
            status, body = http("GET", f"{self.hangar_url}/health", timeout=5)
            return status == 200 and isinstance(body, dict) and body.get("status") == "ok"

        poll("Hangar to become healthy", healthy, HEALTH_TIMEOUT)

    def stop_provider(self) -> None:
        self.docker("stop", "-t", "10", self.gitea)

    def start_provider(self) -> None:
        self.docker("start", self.gitea)
        self.wait_gitea()

    def logs(self, name: str) -> str:
        proc = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        return proc.stdout + proc.stderr

    def save_logs(self, report: Path) -> None:
        (report / "logs").mkdir(parents=True, exist_ok=True)
        for kind, name in self.created:
            if kind == "container":
                role = "gitea" if name == self.gitea else "hangar"
                (report / "logs" / f"{role}.log").write_text(self.logs(name))

    def cleanup(self) -> None:
        for kind, name in reversed(self.created):
            if kind == "container":
                self.docker("rm", "-f", "-v", name, check_rc=False)
            else:
                self.docker("network", "rm", name, check_rc=False)


# --------------------------------------------------------------------------------------
# The rehearsal
# --------------------------------------------------------------------------------------


class Rehearsal:
    def __init__(self, stack: Stack, image: str, platform: str, report: Path) -> None:
        self.stack = stack
        self.image = image
        self.platform = platform
        self.report = report
        self.steps: list[dict[str, Any]] = []
        self.key = _fernet_key()
        self.proxy_secret = secrets.token_urlsafe(36)
        self.reviewer_password = secrets.token_urlsafe(24)
        self.operator_password = secrets.token_urlsafe(24)
        self.reviewer_token = ""
        self.operator_token = ""
        self.connection = ""
        self.preview: dict[str, Any] = {}
        self.pr_url = ""
        self.pr_number = 0

    # --- plumbing ---------------------------------------------------------------------

    def secrets(self) -> list[str]:
        return [
            self.key,
            self.proxy_secret,
            self.reviewer_password,
            self.operator_password,
            self.reviewer_token,
            self.operator_token,
        ]

    def hangar_env(self) -> dict[str, str]:
        return {
            "HANGAR_ACCESS_MODE": "forward-auth",
            "HANGAR_FORWARD_AUTH_ALLOWED_USER": OPERATOR,
            "HANGAR_TRUSTED_PROXY_SECRET": self.proxy_secret,
            "HANGAR_SECRET_KEY": self.key,
            "HANGAR_SEED_DEMO_DATA": "false",
            # The in-container bind; reachability is the loopback-only publish.
            "HANGAR_ALLOW_PUBLIC_BIND": "true",
            # Only the rehearsal's own syncs run, and a kept snapshot turns stale within the
            # outage. Both are documented tuning knobs, not security gates.
            "HANGAR_POLL_INTERVAL_SECONDS": "3600",
            "HANGAR_STALE_AFTER_SECONDS": str(STALE_AFTER),
        }

    def operator_headers(self, user: str = OPERATOR, secret: str | None = None) -> dict[str, str]:
        return {
            "Remote-User": user,
            "X-Hangar-Proxy-Secret": secret or self.proxy_secret,
        }

    def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return http(
            method,
            f"{self.stack.hangar_url}/api/v1{path}",
            body,
            self.operator_headers(),
        )

    def ok(self, method: str, path: str, body: Any = None, want: int = 200) -> Any:
        status, data = self.api(method, path, body)
        check(
            status == want,
            f"{method} {path} -> {status}, expected {want}: {str(data)[:400]}",
        )
        return data

    def gitea(self, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        status, data = http(
            method,
            f"{self.stack.gitea_url}/api/v1{path}",
            body,
            {"Authorization": f"token {token or self.reviewer_token}"},
        )
        check(200 <= status < 300, f"Gitea {method} {path} -> {status}: {str(data)[:300]}")
        return data

    def basic(self, user: str, password: str) -> dict[str, str]:
        raw = base64.b64encode(f"{user}:{password}".encode()).decode()
        return {"Authorization": f"Basic {raw}"}

    def connection_card(self) -> dict[str, Any]:
        cards = self.ok("GET", "/providers")["connections"]
        found = [c for c in cards if c["id"] == self.connection]
        check(len(found) == 1, f"connection {self.connection} not listed once")
        return dict(found[0])

    def repo_detail(self, repo: str = REPO) -> dict[str, Any]:
        return dict(self.ok("GET", f"/repos/{self.connection}/{repo}"))

    def sync_and_wait(self, outcome: str) -> dict[str, Any]:
        before = self.connection_card().get("last_attempt_at")
        accepted = self.ok("POST", f"/providers/{self.connection}/sync", want=202)
        check(
            accepted.get("connection_id") == self.connection,
            f"sync accepted {accepted}",
        )

        def attempted() -> dict[str, Any] | None:
            card = self.connection_card()
            if card.get("last_attempt_at") and card.get("last_attempt_at") != before:
                return card
            return None

        card = poll("the sync attempt to be recorded", attempted)
        got = (card.get("last_attempt") or {}).get("outcome")
        check(
            got == outcome,
            f"sync outcome {got!r}, expected {outcome!r}: {card.get('last_attempt')}",
        )
        return card

    def step(self, name: str, fn: Callable[[dict[str, Any]], None]) -> bool:
        record: dict[str, Any] = {"name": name, "details": {}}
        start = time.monotonic()
        try:
            fn(record["details"])
            record["result"] = "pass"
        except Exception as exc:  # noqa: BLE001 - every step reports; later steps are skipped
            record["result"] = "fail"
            record["error"] = f"{type(exc).__name__}: {exc}"[:2000]
        record["elapsed_seconds"] = round(time.monotonic() - start, 1)
        print(
            f"OPERATOR {record['result'].upper()} {name} ({record['elapsed_seconds']}s)",
            flush=True,
        )
        self.steps.append(record)
        return record["result"] == "pass"

    # --- steps ------------------------------------------------------------------------

    def setup(self, d: dict[str, Any]) -> None:
        self.stack.start(self.hangar_env(), (REVIEWER, self.reviewer_password))
        check(
            self.stack.gitea_version == GITEA_VERSION,
            f"Gitea {self.stack.gitea_version}, expected {GITEA_VERSION}",
        )
        scopes = ["write:admin", "write:organization", "write:repository", "write:user"]
        self.reviewer_token = self._token(REVIEWER, self.reviewer_password, "gng-reviewer", scopes)
        self.gitea("POST", "/orgs", {"username": ORG})
        for name in REPOS:
            self.gitea(
                "POST",
                f"/orgs/{ORG}/repos",
                {
                    "name": name,
                    "auto_init": True,
                    "private": False,
                    "default_branch": "main",
                },
            )
        self.gitea(
            "POST",
            "/admin/users",
            {
                "username": OPERATOR,
                "email": f"{OPERATOR}@example.invalid",
                "password": self.operator_password,
                "must_change_password": False,
            },
        )
        team = self.gitea(
            "POST",
            f"/orgs/{ORG}/teams",
            {
                "name": "operators",
                "permission": "write",
                "includes_all_repositories": True,
                "units": ["repo.code", "repo.pulls", "repo.issues", "repo.releases"],
            },
        )
        self.gitea("PUT", f"/teams/{team['id']}/members/{OPERATOR}")
        # The connection's credential: repositories only, owned by the operator account.
        self.operator_token = self._token(
            OPERATOR,
            self.operator_password,
            "gng-operator",
            ["write:repository", "read:organization", "read:user"],
        )
        d.update(
            gitea_version=self.stack.gitea_version,
            fleet={ORG: list(REPOS)},
            operator_token_scopes=[
                "write:repository",
                "read:organization",
                "read:user",
            ],
            reviewer="administrator account, separate from the operator",
        )

    def _token(self, user: str, password: str, name: str, scopes: list[str]) -> str:
        status, body = http(
            "POST",
            f"{self.stack.gitea_url}/api/v1/users/{user}/tokens",
            {"name": name, "scopes": scopes},
            self.basic(user, password),
        )
        check(status == 201 and isinstance(body, dict), f"token for {user} -> {status}")
        return str(body["sha1"])

    def protected_access(self, d: dict[str, Any]) -> None:
        url = f"{self.stack.hangar_url}/api/v1/fleet/overview"
        cases = {
            "no headers": {},
            "identity without the proxy secret": {"Remote-User": OPERATOR},
            "wrong proxy secret": self.operator_headers(secret="x" * 48),
            "another user": self.operator_headers(user="mallory"),
        }
        observed = {}
        for label, headers in cases.items():
            status, _ = http("GET", url, headers=headers)
            observed[label] = status
            check(status in (401, 403), f"{label}: {status}, expected 401/403")
        status, _ = http("GET", url, headers=self.operator_headers())
        observed["allowed operator"] = status
        check(status == 200, f"allowed operator: {status}")
        status, body = http("GET", f"{self.stack.hangar_url}/health")
        check(status == 200 and body.get("status") == "ok", f"liveness {status} {body}")
        health = self.ok("GET", "/health")
        check(health.get("access_mode") == "forward-auth", f"access mode {health}")
        d.update(observed=observed, access_mode=health.get("access_mode"))

    def scoped_sync(self, d: dict[str, Any]) -> None:
        card = self.ok(
            "POST",
            "/providers",
            {
                "provider_type": "gitea",
                "label": f"gitea:{ORG}",
                "scope": f"org · {ORG}",
                "credential": self.operator_token,
                "owner": ORG,
                "base_url": self.stack.gitea_for_hangar,
                "writable": True,
                "repo_allowlist": list(SELECTED),
            },
            want=201,
        )
        self.connection = str(card["id"])
        check(card.get("demo") is False, "the connection is not a demo connection")
        check(card.get("selection") == "subset", f"selection {card.get('selection')}")
        listing = self.ok("GET", f"/providers/{self.connection}/repos")
        available = sorted(r["name"] for r in listing["available"])
        check(available == sorted(REPOS), f"available {available}")
        check(
            sorted(listing["selected"]) == sorted(SELECTED),
            f"selected {listing['selected']}",
        )
        card = self.sync_and_wait("ok")
        attempt = card["last_attempt"]
        check(attempt.get("listing_complete") is True, f"listing incomplete: {attempt}")
        check(
            attempt.get("observed") == len(SELECTED),
            f"observed {attempt.get('observed')}",
        )
        for name in SELECTED:
            self.repo_detail(name)
        status, _ = self.api("GET", f"/repos/{self.connection}/docs")
        check(status == 404, f"unselected repo docs has a snapshot ({status})")
        status, _ = self.api("POST", "/providers/does-not-exist/sync")
        check(status == 404, f"sync of an unknown connection -> {status}")
        d.update(
            connection=self.connection,
            available=available,
            selected=sorted(SELECTED),
            attempt={k: attempt.get(k) for k in ("outcome", "listed", "observed", "requests")},
            unselected_snapshot=False,
        )

    def score_explanation(self, d: dict[str, Any]) -> None:
        detail = self.repo_detail()
        problems = score_reconciles(detail)
        check(not problems, "; ".join(problems))
        item = checks_of(detail)[CHECK]
        check(item["status"] == "fail" and item.get("evidence"), f"{CHECK}: {item}")
        d.update(
            score={k: detail["score"][k] for k in ("score_pct", "numerator", "denominator")},
            check={CHECK: {"status": item["status"], "evidence": item["evidence"]}},
        )

    def stale_data_recovery(self, d: dict[str, Any]) -> None:
        before = self.connection_card()
        score_before = self.repo_detail()["score"]["numerator"]
        self.stack.stop_provider()
        failed = self.sync_and_wait("failed")
        reason = (failed.get("last_attempt") or {}).get("reason")
        check(
            bool(reason),
            f"the failed attempt names no reason: {failed.get('last_attempt')}",
        )
        check(
            failed.get("last_sync_at") == before.get("last_sync_at"),
            "a failed sync moved last_sync_at",
        )
        check(
            self.repo_detail()["score"]["numerator"] == score_before,
            "the last good snapshot changed during the outage",
        )

        def flagged() -> dict[str, Any] | None:
            fresh = self.repo_detail()["freshness"]
            return fresh if fresh.get("stale") is True else None

        stale = poll("the kept snapshot to be flagged stale", flagged, STALE_AFTER * 4)
        self.stack.start_provider()
        recovered = self.sync_and_wait("ok")
        check(
            str(recovered.get("last_sync_at")) > str(before.get("last_sync_at")),
            "recovery did not advance last_sync_at",
        )
        fresh = self.repo_detail()["freshness"]
        check(
            fresh.get("stale") is False and fresh.get("sync_error") is None,
            f"after recovery {fresh}",
        )
        d.update(
            outage_reason=reason,
            last_good_kept=True,
            stale_flagged=stale.get("stale"),
            recovered={
                "stale": fresh.get("stale"),
                "sync_error": fresh.get("sync_error"),
            },
        )

    def reviewed_pr(self, d: dict[str, Any]) -> None:
        base = f"/repos/{self.connection}/{REPO}/checks/{CHECK}"
        self.preview = dict(self.ok("GET", f"{base}/remediation-preview"))
        p = self.preview
        check(p.get("simulated") is False, "the preview is simulated")
        check(
            p.get("kind") == "config_pr" and p.get("path") == "LICENSE",
            f"preview {p.get('kind')} {p.get('path')}",
        )
        check(
            bool(p.get("plan_digest")) and bool(p.get("base_revision")),
            "no plan digest or base revision",
        )
        result = self.ok(
            "POST",
            f"{base}/remediate",
            {"kind": "config_pr", "plan_digest": p["plan_digest"]},
        )
        check(
            result.get("outcome") == "pr_opened",
            f"remediate outcome {result.get('outcome')}",
        )
        check(result.get("simulated") is False, "remediation reported simulated")
        self.pr_url = str(result["pr_url"])
        self.pr_number = int(result["remediation"]["pr_number"])
        pr = self.gitea("GET", f"/repos/{ORG}/{REPO}/pulls/{self.pr_number}")
        check(
            pr.get("user", {}).get("login") == OPERATOR,
            f"PR author {pr.get('user', {}).get('login')}",
        )
        check(
            pr.get("html_url") == self.pr_url,
            f"PR URL {pr.get('html_url')} != {self.pr_url}",
        )
        content = self._file(REPO, str(p["path"]), str(p["branch"]))
        problems = pr_matches_preview(p, pr, content)
        check(not problems, "; ".join(problems))
        head = self.gitea("GET", f"/repos/{ORG}/{REPO}/branches/main")["commit"]["id"]
        check(
            head == p["base_revision"],
            f"the default branch moved: {head} != {p['base_revision']}",
        )
        again = self.ok(
            "POST",
            f"{base}/remediate",
            {"kind": "config_pr", "plan_digest": p["plan_digest"]},
        )
        check(again.get("idempotent_hit") is True, f"repeat was not idempotent: {again}")
        pulls = self.gitea("GET", f"/repos/{ORG}/{REPO}/pulls?state=all")
        check(len(pulls) == 1, f"{len(pulls)} PRs on the server after a repeat")
        d.update(
            pr_number=self.pr_number,
            branch=p["branch"],
            base=p["base_branch"],
            default_branch_unchanged=True,
            repeat_idempotent=True,
            author=OPERATOR,
        )

    def _file(self, repo: str, path: str, ref: str) -> str | None:
        status, body = http(
            "GET",
            f"{self.stack.gitea_url}/api/v1/repos/{ORG}/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}",
            headers={"Authorization": f"token {self.reviewer_token}"},
        )
        if status != 200 or not isinstance(body, dict):
            return None
        return base64.b64decode(body.get("content") or "").decode("utf-8", "replace")

    def _try_merge(self) -> bool:
        status, body = http(
            "POST",
            f"{self.stack.gitea_url}/api/v1/repos/{ORG}/{REPO}/pulls/{self.pr_number}/merge",
            {"Do": "merge"},
            {"Authorization": f"token {self.reviewer_token}"},
        )
        if merge_not_ready(status, body):
            return False
        check(
            200 <= status < 300,
            f"Gitea merge of PR #{self.pr_number} -> {status}: {str(body)[:300]}",
        )
        return True

    def verified_pass(self, d: dict[str, Any]) -> None:
        base = f"/repos/{self.connection}/{REPO}/checks/{CHECK}"
        score_before = self.repo_detail()["score"]["numerator"]
        early = self.ok("POST", f"{base}/reconcile")
        check(early.get("state") == "pr_open", f"before the merge: {early.get('state')}")
        check(
            early.get("determination") == "fail",
            f"before the merge: {early.get('determination')}",
        )
        poll(f"Gitea to accept the merge of PR #{self.pr_number}", self._try_merge)
        merged = self.gitea("GET", f"/repos/{ORG}/{REPO}/pulls/{self.pr_number}")
        check(merged.get("merged") is True, "the reviewer's merge did not land")
        done = self.ok("POST", f"{base}/reconcile")
        verification = (done.get("remediation") or {}).get("verification") or {}
        check(done.get("state") == "verified", f"after the merge: {done.get('state')}")
        check(
            verification.get("status") == "verified_pass",
            f"verification {verification}",
        )
        check(
            verification.get("revision") == merged.get("merge_commit_sha"),
            f"verified at {verification.get('revision')}, merged as {merged.get('merge_commit_sha')}",
        )
        detail = self.repo_detail()
        item = checks_of(detail)[CHECK]
        check(
            item["determination"] == "verified_pass",
            f"{CHECK} now {item['determination']}",
        )
        check(
            detail["score"]["numerator"] == score_before + 1,
            "the score did not count the pass",
        )
        check(not score_reconciles(detail), "the score no longer reconciles")
        d.update(
            before_merge={
                "state": early.get("state"),
                "determination": early.get("determination"),
            },
            merged_by=REVIEWER,
            merge_commit=merged.get("merge_commit_sha"),
            verification=verification.get("status"),
        )

    def audit_review(self, d: dict[str, Any]) -> None:
        entries = self.ok("GET", "/providers/audit")
        check(isinstance(entries, list), f"audit is not a list: {str(entries)[:200]}")
        problems = review_audit(entries, REPO, CHECK, OPERATOR, self.pr_url)
        check(not problems, "; ".join(problems))
        d.update(entries=[e.get("outcome") for e in entries], actor=OPERATOR)

    def artifacts_secret_free(self, d: dict[str, Any]) -> None:
        files = [f for f in self.report.rglob("*") if f.is_file()]
        bad = leaked(files, self.secrets())
        check(not bad, f"a generated secret appears in {bad}")
        d["files_scanned"] = len(files)

    # --- driver -----------------------------------------------------------------------

    def execute(self) -> int:
        self.report.mkdir(parents=True, exist_ok=True)
        started = utc()
        order: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
            ("setup", self.setup),
            ("protected-access", self.protected_access),
            ("scoped-sync", self.scoped_sync),
            ("score-explanation", self.score_explanation),
            ("stale-data-recovery", self.stale_data_recovery),
            ("reviewed-pr", self.reviewed_pr),
            ("verified-pass", self.verified_pass),
            ("audit-review", self.audit_review),
        ]
        try:
            for name, fn in order:
                if not self.step(name, fn):
                    break
        finally:
            try:
                self.stack.save_logs(self.report)
            finally:
                self.stack.cleanup()
        self.step("artifacts-secret-free", self.artifacts_secret_free)
        passed = [s["name"] for s in self.steps if s["result"] == "pass"] == list(STEPS)
        self.write_report(started, passed)
        return 0 if passed else 1

    def write_report(self, started: str, passed: bool) -> None:
        doc = {
            "result": "pass" if passed else "fail",
            "image": self.image,
            "platform": self.platform,
            "revision": os.environ.get("GITHUB_SHA"),
            "head": os.environ.get("HEAD_SHA"),
            "run": (
                f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}"
                f"/actions/runs/{os.environ['GITHUB_RUN_ID']}"
                if os.environ.get("GITHUB_RUN_ID")
                else None
            ),
            "gitea_version": self.stack.gitea_version or None,
            "started_at": started,
            "finished_at": utc(),
            "steps": self.steps,
        }
        text = json.dumps(doc, indent=2)
        check(
            not any(s and s in text for s in self.secrets()),
            "a secret reached the report",
        )
        (self.report / "operator-rehearsal.json").write_text(text + "\n")
        lines = [
            f"# Operator rehearsal — {doc['result'].upper()}",
            "",
            f"Image `{self.image}` on {self.platform}; Gitea {doc['gitea_version']}.",
            "",
            "| Step | Result | Seconds |",
            "|---|---|---|",
            *[f"| {s['name']} | {s['result']} | {s['elapsed_seconds']} |" for s in self.steps],
        ]
        for s in self.steps:
            if s.get("error"):
                lines += ["", f"**{s['name']}**: {s['error']}"]
        md = "\n".join(lines) + "\n"
        (self.report / "operator-rehearsal.md").write_text(md)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a") as fh:
                fh.write(md)


def _fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--image", required=True)
    parser.add_argument("--platform", required=True, choices=("linux/amd64", "linux/arm64"))
    parser.add_argument("--report-dir", type=Path, default=Path("operator-report"))
    parser.add_argument("--port", type=int, default=18095)
    parser.add_argument("--gitea-port", type=int, default=13000)
    args = parser.parse_args(argv)
    report = args.report_dir.resolve()
    stack = DockerStack(args.image, args.platform, args.port, args.gitea_port)
    return Rehearsal(stack, args.image, args.platform, report).execute()


if __name__ == "__main__":
    sys.exit(main())
