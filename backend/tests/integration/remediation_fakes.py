"""Stateful, respx-backed GitHub and Gitea fakes for spec 009 remediation tests.

Each fake models just enough of the provider to exercise a correction end to end through the
real adapter and its real HTTP client: branches (name -> commit), files per commit, pull
requests and, for GitHub, the two Dependabot repository settings. Every request is recorded,
and any write the remediation contract forbids (a ref update or delete, a write to the
default branch, a force flag) is recorded in ``violations`` so a test can assert none occurred.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field

import httpx
import respx

GITHUB_API = "https://api.github.com"
GITEA_WEB = "https://gitea.example.com"
GITEA_API = f"{GITEA_WEB}/api/v1"


def _sha(seed: str) -> str:
    return hashlib.sha1(seed.encode()).hexdigest()  # noqa: S324 - a fake commit id


@dataclass
class _Repo:
    """Commits are immutable snapshots of ``{path: text}``; branches point at commits."""

    default_branch: str = "main"
    commits: dict[str, dict[str, str]] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    ahead: dict[str, int] = field(default_factory=dict)
    pulls: list[dict] = field(default_factory=list)
    writes: list[tuple[str, str, dict]] = field(default_factory=list)  # (verb, path, body)
    requests: list[tuple[str, str]] = field(default_factory=list)  # every (method, path) seen
    violations: list[str] = field(default_factory=list)
    next_pr: int = 77

    def __post_init__(self) -> None:
        if not self.branches:
            self.commit(self.default_branch, {})

    # ------------------------------------------------------------ test setup helpers
    def commit(self, branch: str, files: dict[str, str]) -> str:
        """Point ``branch`` at a new commit holding ``files`` (merged over its parent)."""
        parent = self.commits.get(self.branches.get(branch, ""), {})
        snapshot = {**parent, **files}
        sha = _sha(f"{branch}:{len(self.commits)}:{json.dumps(snapshot, sort_keys=True)}")
        self.commits[sha] = snapshot
        self.branches[branch] = sha
        return sha

    def branch_from_base(self, name: str, *, edits: dict[str, str] | None = None) -> None:
        """An existing review branch: cut from the default branch, plus ``edits`` (commits
        the base does not have — a user's work, or Hangar's earlier write)."""
        self.branches[name] = self.branches[self.default_branch]
        if edits:
            self.commit(name, edits)
            self.ahead[name] = 1

    def open_pr(self, branch: str, number: int, *, state: str = "open", merged: bool = False):
        pr = {
            "number": number,
            "state": state,
            "merged": merged,
            "head": {"ref": branch},
            "merged_at": "2026-12-01T10:00:00Z" if merged else None,
            "merge_commit_sha": _sha(f"merge{number}") if merged else None,
        }
        self.pulls.append(pr)
        return pr

    @property
    def base_sha(self) -> str:
        return self.branches[self.default_branch]

    def text(self, branch: str, path: str) -> str | None:
        return self.commits[self.branches[branch]].get(path)

    def _resolve(self, ref: str) -> dict[str, str] | None:
        if ref in self.branches:
            return self.commits[self.branches[ref]]
        return self.commits.get(ref)

    def _file_json(self, ref: str, path: str) -> httpx.Response:
        tree = self._resolve(ref)
        if tree is None or path not in tree:
            return httpx.Response(404, json={"message": "Not Found"})
        text = tree[path]
        return httpx.Response(
            200,
            json={
                "type": "file",
                "path": path,
                "sha": _sha(f"blob:{text}"),
                "content": base64.b64encode(text.encode()).decode(),
                "encoding": "base64",
            },
        )

    def _write_file(self, branch: str, path: str, body: dict, *, update: bool) -> httpx.Response:
        if branch == self.default_branch:
            self.violations.append(f"wrote {path} on the default branch")
        if branch not in self.branches:
            return httpx.Response(404, json={"message": "branch not found"})
        current = self.commits[self.branches[branch]].get(path)
        if update and (current is None or body.get("sha") != _sha(f"blob:{current}")):
            return httpx.Response(409, json={"message": "sha does not match"})
        if not update and current is not None:
            return httpx.Response(422, json={"message": "file exists"})
        text = base64.b64decode(body["content"]).decode()
        self.commit(branch, {path: text})
        self.ahead[branch] = self.ahead.get(branch, 0) + 1
        return httpx.Response(201, json={"content": {"path": path}})


class FakeGitHub(_Repo):
    """``owner/name`` on api.github.com, plus Dependabot alerts / security-updates and private
    vulnerability reporting state."""

    def __init__(self, owner: str = "acme", name: str = "r", **kw) -> None:
        super().__init__(**kw)
        self.owner, self.name = owner, name
        self.alerts_on = False
        self.security_updates_on = False
        self.fail_enable_security_updates = False
        self.pvr_on = False
        # The PUT is accepted (204) but the setting does not take (a read-back shows it off).
        self.pvr_enable_ignored = False
        self.pr_read_status: int | None = None  # force an error status on PR reads
        # Spec 011 switches. ``revoked``: the grant was withdrawn — every request answers 403
        # (the token still authenticates; it may no longer act on this repository).
        # ``credential_refused``: the credential itself was revoked or expired — every request
        # answers 401 (#256). ``timeout_after_pr``: the next PR creation is ACCEPTED, then the
        # reply never arrives.
        self.revoked = False
        self.credential_refused = False
        # #256: reads are answered, the first WRITE answers 401 (revoked mid-correction).
        self.refuse_writes = False
        self.timeout_after_pr = False

    def install(self, mock: respx.MockRouter) -> None:
        base = rf"{re.escape(GITHUB_API)}/repos/{self.owner}/{self.name}"
        mock.route(url__regex=rf"{base}/.*").mock(side_effect=self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path.split(f"/repos/{self.owner}/{self.name}", 1)[1]
        q = request.url.params
        body = json.loads(request.content) if request.content else {}
        self.requests.append((method, path))
        if self.credential_refused or (self.refuse_writes and method != "GET"):
            return httpx.Response(401, json={"message": "Bad credentials"})
        if self.revoked:
            return httpx.Response(403, json={"message": "Resource not accessible by integration"})
        if body.get("force"):
            self.violations.append(f"force flag on {method} {path}")
        if method in ("PATCH", "DELETE") and "/git/refs" in path:
            self.violations.append(f"{method} {path}")
            return httpx.Response(422)
        if m := re.fullmatch(r"/git/ref/heads/(.+)", path):
            sha = self.branches.get(m.group(1))
            return (
                httpx.Response(200, json={"object": {"sha": sha}})
                if sha
                else httpx.Response(404, json={"message": "Not Found"})
            )
        if path == "/git/refs" and method == "POST":
            name = body["ref"].removeprefix("refs/heads/")
            self.writes.append(("create_ref", name, body))
            if name in self.branches:
                return httpx.Response(422, json={"message": "Reference already exists"})
            self.branches[name] = body["sha"]
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})
        if m := re.fullmatch(r"/contents/(.+)", path):
            if method == "GET":
                return self._file_json(q.get("ref", self.default_branch), m.group(1))
            if method == "PUT":
                self.writes.append(("put_file", m.group(1), body))
                return self._write_file(
                    body.get("branch", self.default_branch), m.group(1), body, update="sha" in body
                )
        if m := re.fullmatch(r"/compare/([^.]+)\.\.\.(.+)", path):
            return httpx.Response(200, json={"ahead_by": self.ahead.get(m.group(2), 0)})
        if path == "/pulls" and method == "GET":
            head = q.get("head", "").split(":", 1)[-1]
            want = q.get("state", "open")
            hits = [
                self._pr_json(p)
                for p in self.pulls
                if want in ("all", p["state"]) and (not head or p["head"]["ref"] == head)
            ]
            return httpx.Response(200, json=hits)
        if path == "/pulls" and method == "POST":
            self.writes.append(("create_pr", body["head"], body))
            if body["head"] == self.default_branch:
                self.violations.append("PR from the default branch")
            if any(p["state"] == "open" and p["head"]["ref"] == body["head"] for p in self.pulls):
                # As GitHub does: one open PR per head branch, so no retry can duplicate it.
                return httpx.Response(422, json={"message": "A pull request already exists"})
            pr = self.open_pr(body["head"], self.next_pr)
            self.next_pr += 1
            if self.timeout_after_pr:
                self.timeout_after_pr = False
                raise httpx.ReadTimeout("the reply never arrived", request=request)
            return httpx.Response(201, json=self._pr_json(pr))
        if m := re.fullmatch(r"/pulls/(\d+)", path):
            if self.pr_read_status is not None:
                return httpx.Response(self.pr_read_status, json={"message": "unavailable"})
            for p in self.pulls:
                if p["number"] == int(m.group(1)):
                    return httpx.Response(200, json=self._pr_json(p))
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "/vulnerability-alerts":
            if method == "PUT":
                self.writes.append(("enable_alerts", path, body))
                self.alerts_on = True
                return httpx.Response(204)
            return httpx.Response(204) if self.alerts_on else httpx.Response(404)
        if path == "/automated-security-fixes":
            if method == "PUT":
                self.writes.append(("enable_security_updates", path, body))
                if self.fail_enable_security_updates or not self.alerts_on:
                    return httpx.Response(422, json={"message": "Validation Failed"})
                self.security_updates_on = True
                return httpx.Response(204)
            return httpx.Response(200, json={"enabled": self.security_updates_on, "paused": False})
        if path == "/private-vulnerability-reporting":
            if method == "PUT":
                self.writes.append(("enable_pvr", path, body))
                if not self.pvr_enable_ignored:
                    self.pvr_on = True
                return httpx.Response(204)
            return httpx.Response(200, json={"enabled": self.pvr_on})
        self.violations.append(f"unexpected {method} {path}")
        return httpx.Response(404, json={"message": "Not Found"})

    def _pr_json(self, pr: dict) -> dict:
        return {
            **pr,
            "html_url": f"https://github.com/{self.owner}/{self.name}/pull/{pr['number']}",
        }


class FakeGitea(_Repo):
    """``owner/name`` on gitea.example.com."""

    def __init__(self, owner: str = "acme", name: str = "hangar", **kw) -> None:
        super().__init__(**kw)
        self.owner, self.name = owner, name
        # #256: ``credential_refused`` answers every request 401 (the token was revoked);
        # ``refuse_writes`` answers reads and refuses the first write with 401.
        self.credential_refused = False
        self.refuse_writes = False

    def install(self, mock: respx.MockRouter) -> None:
        base = rf"{re.escape(GITEA_API)}/repos/{self.owner}/{self.name}"
        mock.route(url__regex=rf"{base}/.*").mock(side_effect=self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path.split(f"/repos/{self.owner}/{self.name}", 1)[1]
        q = request.url.params
        body = json.loads(request.content) if request.content else {}
        self.requests.append((method, path))
        if self.credential_refused or (self.refuse_writes and method != "GET"):
            return httpx.Response(401, json={"message": "token is required"})
        if method in ("PATCH", "DELETE"):
            self.violations.append(f"{method} {path}")
            return httpx.Response(422)
        if path == "/branches" and method == "POST":
            name = body["new_branch_name"]
            self.writes.append(("create_branch", name, body))
            if name in self.branches:
                return httpx.Response(409, json={"message": "branch exists"})
            self.branches[name] = self.branches[body["old_branch_name"]]
            return httpx.Response(201, json={"name": name})
        if m := re.fullmatch(r"/branches/(.+)", path):
            sha = self.branches.get(m.group(1))
            return (
                httpx.Response(200, json={"name": m.group(1), "commit": {"id": sha}})
                if sha
                else httpx.Response(404, json={"message": "not found"})
            )
        if m := re.fullmatch(r"/contents/(.+)", path):
            if method == "GET":
                return self._file_json(q.get("ref", self.default_branch), m.group(1))
            self.writes.append((f"{method.lower()}_file", m.group(1), body))
            return self._write_file(
                body.get("branch", self.default_branch), m.group(1), body, update=method == "PUT"
            )
        if m := re.fullmatch(r"/compare/([^.]+)\.\.\.(.+)", path):
            return httpx.Response(200, json={"total_commits": self.ahead.get(m.group(2), 0)})
        if path == "/pulls" and method == "GET":
            want = q.get("state", "open")
            return httpx.Response(
                200, json=[self._pr_json(p) for p in self.pulls if want in ("all", p["state"])]
            )
        if path == "/pulls" and method == "POST":
            self.writes.append(("create_pr", body["head"], body))
            pr = self.open_pr(body["head"], self.next_pr)
            self.next_pr += 1
            return httpx.Response(201, json=self._pr_json(pr))
        if m := re.fullmatch(r"/pulls/(\d+)", path):
            for p in self.pulls:
                if p["number"] == int(m.group(1)):
                    return httpx.Response(200, json=self._pr_json(p))
            return httpx.Response(404, json={"message": "not found"})
        self.violations.append(f"unexpected {method} {path}")
        return httpx.Response(404, json={"message": "not found"})

    def _pr_json(self, pr: dict) -> dict:
        return {**pr, "html_url": f"{GITEA_WEB}/{self.owner}/{self.name}/pulls/{pr['number']}"}
