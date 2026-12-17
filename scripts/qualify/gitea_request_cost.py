"""Measure what one Gitea repository's interrogation costs against a REAL Gitea server (#226).

Runs Hangar's own Gitea adapter in-process against a live instance (CI starts
``gitea/gitea:1.24`` as a service container; see ``.github/workflows/gitea-live.yml``) and
records, for each repository shape, every request the adapter sends, by endpoint and status.
Nothing is mocked. It fails (exit 1) on the first unmet expectation and prints a JSON
evidence record either way; it never reports a step it did not observe.

What it measures, on a disposable organization it provisions itself:

1. ``typical`` — an initialized repository with a README, a workflow and topics: the first
   interrogation, then a second one with nothing changed. The second reads no tree and no file
   (both are remembered by SHA) and reaches the same determinations.
2. ``empty`` — a repository created without an initial commit: its branch read finds no head,
   and the file checks are settled by one root-directory read, never one probe per path.
3. Whether this Gitea's repository body carries ``topics`` (then ``…/topics`` is not read).

Usage (the admin user must already exist on the server)::

    python scripts/qualify/gitea_request_cost.py --base-url http://localhost:3000 \\
        --admin-user hangar-admin --admin-password '...'
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

_WORKFLOW = "on:\n  pull_request:\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
# File checks a repository without those files fails; never unknown with a read token.
_ABSENT_FILE_CHECKS = {"security_md", "codeowners", "lockfile", "changelog"}


class QualificationError(AssertionError):
    pass


def _expect(cond: bool, what: str, observed: object) -> None:
    if not cond:
        raise QualificationError(f"{what}: observed {observed!r}")


class _Admin:
    """Setup-side admin calls (provisioning), not Hangar's code path."""

    def __init__(self, base_url: str, user: str, password: str) -> None:
        self.api = f"{base_url.rstrip('/')}/api/v1"
        self.user = user
        basic = httpx.Client(auth=(user, password), timeout=30)
        self._basic = basic
        token = self.token(
            "hangar-cost-admin",
            ["write:admin", "write:organization", "write:repository", "write:user"],
        )
        self.http = httpx.Client(headers={"Authorization": f"token {token}"}, timeout=30)

    def token(self, name: str, scopes: list[str]) -> str:
        r = self._basic.post(
            f"{self.api}/users/{self.user}/tokens", json={"name": name, "scopes": scopes}
        )
        r.raise_for_status()
        return str(r.json()["sha1"])

    def version(self) -> str:
        return str(self.http.get(f"{self.api}/version").json().get("version"))

    def org(self, name: str) -> None:
        self.http.post(f"{self.api}/orgs", json={"username": name}).raise_for_status()

    def repo(self, org: str, name: str, *, init: bool) -> None:
        self.http.post(
            f"{self.api}/orgs/{org}/repos",
            json={"name": name, "auto_init": init, "private": False, "default_branch": "main"},
        ).raise_for_status()

    def put_file(self, org: str, repo: str, path: str, text: str) -> None:
        self.http.post(
            f"{self.api}/repos/{org}/{repo}/contents/{path}",
            json={"content": base64.b64encode(text.encode()).decode(), "message": f"add {path}"},
        ).raise_for_status()

    def topics(self, org: str, repo: str, topics: list[str]) -> None:
        self.http.put(
            f"{self.api}/repos/{org}/{repo}/topics", json={"topics": topics}
        ).raise_for_status()

    def repo_body(self, org: str, repo: str) -> dict:
        return dict(self.http.get(f"{self.api}/repos/{org}/{repo}").json())


def _endpoint(path: str, org: str, repo: str) -> str:
    path = path.split("/api/v1", 1)[-1]
    path = path.replace(f"/repos/{org}/{repo}", "/repos/{o}/{r}")
    path = re.sub(r"/git/trees/[0-9a-f]{40,64}", "/git/trees/{sha}", path)
    return re.sub(r"/contents/.+$", "/contents/{path}", path)


async def run(
    base_url: str, admin_user: str, admin_password: str, evidence: dict[str, Any]
) -> dict[str, Any]:
    """Fill ``evidence`` in place, so the steps observed before a failure survive it."""

    def step(name: str, **observed: object) -> None:
        evidence["steps"].append({"step": name, "result": "observed", **observed})
        print(f"ok  {name} {json.dumps(observed, default=str)}", file=sys.stderr)

    workdir = Path(tempfile.mkdtemp(prefix="hangar-cost-"))
    os.environ["HANGAR_DATABASE_URL"] = f"sqlite+aiosqlite:///{workdir / 'q.db'}"
    os.environ.setdefault("HANGAR_ACCESS_MODE", "disabled")
    if not os.environ.get("HANGAR_SECRET_KEY"):
        from cryptography.fernet import Fernet

        os.environ["HANGAR_SECRET_KEY"] = Fernet.generate_key().decode()

    from hangar.domain.models import Capability, ProviderConnection
    from hangar.providers.base import metered
    from hangar.providers.gitea.adapter import GiteaAdapter

    admin = _Admin(base_url, admin_user, admin_password)
    evidence["gitea_version"] = admin.version()
    org = "cost"
    admin.org(org)
    admin.repo(org, "typical", init=True)
    admin.put_file(org, "typical", ".gitea/workflows/ci.yml", _WORKFLOW)
    admin.topics(org, "typical", ["homelab"])
    admin.repo(org, "empty", init=False)
    read_token = admin.token("hangar-cost-read", ["read:repository", "read:organization"])
    body_has_topics = isinstance(admin.repo_body(org, "typical").get("topics"), list)
    step(
        "provisioned",
        version=evidence["gitea_version"],
        repos={"typical": "README + workflow + topics", "empty": "no initial commit"},
        repo_body_carries_topics=body_has_topics,
    )

    # Record every request the adapter sends (observation only; the call itself is real).
    seen: list[tuple[str, int]] = []
    send = httpx.AsyncClient.send

    async def recording_send(self: httpx.AsyncClient, request: httpx.Request, **kw: Any):
        response = await send(self, request, **kw)
        seen.append((request.url.path, response.status_code))
        return response

    httpx.AsyncClient.send = recording_send  # type: ignore[method-assign]

    conn = ProviderConnection(
        id="gitea-cost",
        label="gitea:cost",
        provider_type="gitea",
        scope="org",
        auth_mode="Scoped token",
        base_url=base_url,
        owner=org,
        granted_capabilities={Capability.read_settings, Capability.read_files},
        has_credential=True,
        token=read_token,
    )
    adapter = GiteaAdapter()

    async def interrogate(repo: str) -> tuple[Any, dict[str, int], int]:
        seen.clear()
        with metered() as meter:
            snap = await adapter.interrogate(conn, repo)
        by_endpoint = collections.Counter(f"{_endpoint(p, org, repo)} {s}" for p, s in seen)
        _expect(snap is not None, f"{repo} interrogated", seen)
        _expect(
            meter.count == len(seen), "the meter counts every request sent", (meter.count, seen)
        )
        return snap, dict(sorted(by_endpoint.items())), meter.count

    def determinations(snap: Any) -> dict:
        return {
            "fails": sorted(snap.fails),
            "unknowns": dict(sorted(snap.unknown_reasons.items())),
        }

    first, first_eps, first_n = await interrogate("typical")
    second, second_eps, second_n = await interrogate("typical")
    _expect(first.observed_revision is not None, "typical has a head revision", first)
    _expect(
        determinations(first) == determinations(second),
        "an unchanged repository reaches the same determinations",
        (determinations(first), determinations(second)),
    )
    _expect(
        not any("/git/trees/" in e or "/contents/" in e for e in second_eps),
        "an unchanged repository reads no tree and no file",
        second_eps,
    )
    _expect(second_n < first_n, "an unchanged repository costs fewer requests", (first_n, second_n))
    _expect(
        ("/repos/{o}/{r}/topics 200" in first_eps) is not body_has_topics,
        "topics are read only when the repository body does not list them",
        first_eps,
    )
    _expect("ci_tests_on_pr" not in first.fails, "the workflow was read", first.fails)
    _expect("readme" not in first.fails, "the README is present", first.fails)
    step(
        "typical repository",
        first_read={"requests": first_n, "by_endpoint": first_eps},
        unchanged={"requests": second_n, "by_endpoint": second_eps},
        revision=first.observed_revision,
    )

    empty, empty_eps, empty_n = await interrogate("empty")
    _expect(empty.observed_revision is None, "an empty repository has no revision", empty)
    _expect(
        not any(e.startswith("/repos/{o}/{r}/contents/{path}") for e in empty_eps),
        "an empty repository is settled without a probe per path",
        empty_eps,
    )
    _expect(
        _ABSENT_FILE_CHECKS <= set(empty.fails),
        "an empty repository's file checks fail (absent), never unknown",
        determinations(empty),
    )
    step("empty repository", requests=empty_n, by_endpoint=empty_eps)
    evidence["result"] = "pass"
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--admin-user", required=True)
    parser.add_argument("--admin-password", required=True)
    parser.add_argument("--evidence", help="also write the JSON evidence record here")
    args = parser.parse_args()
    evidence: dict[str, Any] = {"base_url": args.base_url, "steps": []}
    try:
        asyncio.run(run(args.base_url, args.admin_user, args.admin_password, evidence))
        code = 0
    except Exception as exc:  # any failure is a failed measurement, recorded as such
        evidence["result"] = "fail"
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        code = 1
    text = json.dumps(evidence, indent=2, default=str)
    print(text)
    if args.evidence:
        Path(args.evidence).write_text(text + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
