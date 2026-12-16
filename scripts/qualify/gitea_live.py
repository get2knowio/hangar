"""Read-only qualification of Hangar's Gitea path against a REAL Gitea server (spec 013).

Runs Hangar's own connection, sync and selection code in-process against a live Gitea
instance (CI starts ``gitea/gitea:1.24`` as a service container; see
``.github/workflows/gitea-live.yml``). Nothing is mocked: every provider call is a real HTTP
request to that server. The script fails (exit 1) on the first unmet expectation and prints
a JSON evidence record either way — it never reports a step it did not observe.

What it proves, on a disposable instance it provisions itself:

1. two connections, each with a repository named ``api`` (connection-scoped, no collision);
2. a read-only token: Hangar observes every listed repo and holds no write capability;
3. selection ``none`` → nothing watched or polled; a subset → exactly it; ``all`` → everything,
   and a repository created between two syncs appears on the next sync only under ``all``;
4. deselecting ``api`` on one connection leaves the other connection's ``api`` untouched;
5. revoking the token → the next sync records ``credential_rejected`` and keeps the last good
   snapshots (no simulated data).

Usage (the admin user must already exist on the server)::

    python scripts/qualify/gitea_live.py --base-url http://localhost:3000 \
        --admin-user hangar-admin --admin-password '...'
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx


class QualificationError(AssertionError):
    pass


def _expect(cond: bool, what: str, observed: object) -> None:
    if not cond:
        raise QualificationError(f"{what}: observed {observed!r}")


class Gitea:
    """Setup-side admin calls (provisioning the disposable fleet), not Hangar's code path."""

    def __init__(self, base_url: str, user: str, password: str) -> None:
        self.base = base_url.rstrip("/")
        self.api = f"{self.base}/api/v1"
        self.user = user
        self.http = httpx.Client(auth=(user, password), timeout=30)
        self.admin_token = self.token(
            "hangar-qual-admin",
            ["write:admin", "write:organization", "write:repository", "write:user"],
        )
        self.admin = httpx.Client(
            headers={"Authorization": f"token {self.admin_token}"}, timeout=30
        )

    def wait_ready(self, seconds: int = 90) -> str:
        deadline = time.monotonic() + seconds
        while True:
            try:
                r = httpx.get(f"{self.api}/version", timeout=5)
                if r.status_code == 200:
                    return str(r.json().get("version"))
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise QualificationError("Gitea did not become ready")
            time.sleep(2)

    def token(self, name: str, scopes: list[str]) -> str:
        r = self.http.post(
            f"{self.api}/users/{self.user}/tokens", json={"name": name, "scopes": scopes}
        )
        r.raise_for_status()
        return str(r.json()["sha1"])

    def delete_token(self, name: str) -> None:
        self.http.delete(f"{self.api}/users/{self.user}/tokens/{name}").raise_for_status()

    def org(self, name: str) -> None:
        self.admin.post(f"{self.api}/orgs", json={"username": name}).raise_for_status()

    def repo(self, org: str, name: str) -> None:
        self.admin.post(
            f"{self.api}/orgs/{org}/repos",
            json={"name": name, "auto_init": True, "private": False, "default_branch": "main"},
        ).raise_for_status()


async def run(
    base_url: str, admin_user: str, admin_password: str, evidence: dict[str, Any]
) -> dict[str, Any]:
    """Fill ``evidence`` in place, so the steps observed before a failure survive it."""

    def step(name: str, **observed: object) -> None:
        evidence["steps"].append({"step": name, "result": "observed", **observed})
        print(f"ok  {name} {json.dumps(observed, default=str)}", file=sys.stderr)

    # Hangar runs in-process with its own throwaway database; the import happens after the
    # environment is set because settings are read once.
    workdir = Path(tempfile.mkdtemp(prefix="hangar-qual-"))
    os.environ["HANGAR_DATABASE_URL"] = f"sqlite+aiosqlite:///{workdir / 'q.db'}"
    os.environ.setdefault("HANGAR_ACCESS_MODE", "disabled")
    os.environ["HANGAR_SEED_DEMO_DATA"] = "false"
    if not os.environ.get("HANGAR_SECRET_KEY"):
        from cryptography.fernet import Fernet

        os.environ["HANGAR_SECRET_KEY"] = Fernet.generate_key().decode()

    from sqlalchemy import select

    from hangar.persistence.db import create_all, get_sessionmaker
    from hangar.persistence.models import ConnectionRow, RepoRow
    from hangar.services import connections as conn_service
    from hangar.services.sync import SyncService

    gitea = Gitea(base_url, admin_user, admin_password)
    evidence["gitea_version"] = gitea.wait_ready()
    step("gitea reachable", version=evidence["gitea_version"])

    for org in ("fleet-a", "fleet-b"):
        gitea.org(org)
        gitea.repo(org, "api")
    gitea.repo("fleet-a", "web")
    read_token = gitea.token(
        "hangar-qual-read", ["read:repository", "read:organization", "read:user"]
    )
    step(
        "provisioned",
        orgs=["fleet-a", "fleet-b"],
        repos={"fleet-a": ["api", "web"], "fleet-b": ["api"]},
    )

    await create_all()
    sm = get_sessionmaker()
    sync = SyncService(sm)

    async def names(cid: str) -> set[str]:
        async with sm() as s:
            rows = await s.execute(select(RepoRow.id).where(RepoRow.connection_id == cid))
            return {n for (n,) in rows.all()}

    async def attempt(cid: str) -> dict:
        async with sm() as s:
            row = await s.get(ConnectionRow, cid)
            assert row is not None
            return dict(row.last_attempt or {})

    async def select_repos(cid: str, repos: list[str] | None) -> None:
        from hangar.persistence import repositories as repo_store

        async with sm() as s:
            conn = await conn_service.set_repo_allowlist(s, cid, repos)
            assert conn is not None
            await repo_store.prune_repos_outside_allowlist(s, cid, conn.repo_allowlist)

    async with sm() as s:
        a = await conn_service.add_connection(
            s,
            provider_type="gitea",
            label="gitea:fleet-a",
            scope="org · fleet-a",
            credential=read_token,
            owner="fleet-a",
            base_url=base_url,
        )
        b = await conn_service.add_connection(
            s,
            provider_type="gitea",
            label="gitea:fleet-b",
            scope="org · fleet-b",
            credential=read_token,
            owner="fleet-b",
            base_url=base_url,
        )
    _expect(a.id != b.id, "two connections get distinct ids", (a.id, b.id))
    _expect(
        not a.writes and not b.writes,
        "read-only connections hold no write tier",
        sorted(c.value for c in a.granted_capabilities),
    )
    step("two read-only connections", ids=[a.id, b.id], writes=False)

    for cid in (a.id, b.id):
        await sync.sync_connection(cid, trigger="manual")
    att_a = await attempt(a.id)
    _expect(await names(a.id) == {"api", "web"}, "fleet-a first refresh", await names(a.id))
    _expect(await names(b.id) == {"api"}, "fleet-b first refresh", await names(b.id))
    _expect(
        att_a.get("outcome") == "ok" and att_a.get("listing_complete") is True,
        "first refresh is a complete, ok attempt",
        att_a,
    )
    _expect(att_a.get("observed") == 2, "every listed repo observed", att_a)
    step(
        "first refresh",
        fleet_a=sorted(await names(a.id)),
        fleet_b=sorted(await names(b.id)),
        attempt={k: att_a.get(k) for k in ("outcome", "listed", "observed", "requests")},
    )

    # Selection: none → subset → all, with a repo created between syncs.
    await select_repos(a.id, [])
    await sync.sync_connection(a.id, trigger="allowlist")
    none_attempt = await attempt(a.id)
    _expect(await names(a.id) == set(), "none watches nothing", await names(a.id))
    _expect(none_attempt.get("attempted") == 0, "none polls nothing", none_attempt)
    _expect(await names(b.id) == {"api"}, "other connection's api untouched", await names(b.id))
    step("selection none", watched=[], attempted=0, other_connection=sorted(await names(b.id)))

    await select_repos(a.id, ["api"])
    gitea.repo("fleet-a", "docs")  # newly eligible between syncs
    await sync.sync_connection(a.id, trigger="scheduled")
    _expect(await names(a.id) == {"api"}, "subset is fixed (new repo not added)", await names(a.id))
    step("selection subset", watched=["api"], new_repo_added=False)

    await select_repos(a.id, None)
    await sync.sync_connection(a.id, trigger="scheduled")
    _expect(
        await names(a.id) == {"api", "docs", "web"}, "all includes the new repo", await names(a.id)
    )
    step("selection all", watched=sorted(await names(a.id)), new_repo_added=True)

    # Revocation: the token is deleted on the server.
    before = await names(a.id)
    gitea.delete_token("hangar-qual-read")
    await sync.sync_connection(a.id, trigger="manual")
    rejected = await attempt(a.id)
    _expect(rejected.get("reason") == "credential_rejected", "revoked token is named", rejected)
    _expect(await names(a.id) == before, "last good snapshots kept", await names(a.id))
    async with sm() as s:
        row = await s.get(ConnectionRow, a.id)
        _expect(row is not None and not row.is_demo, "never swapped for demo data", row)
    step("token revoked", reason=rejected.get("reason"), snapshots_kept=sorted(before))

    evidence["result"] = "pass"
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--admin-user", required=True)
    parser.add_argument("--admin-password", required=True)
    parser.add_argument("--evidence", help="also write the JSON evidence record here")
    args = parser.parse_args()
    evidence: dict[str, Any] = {"base_url": args.base_url, "steps": []}
    try:
        asyncio.run(run(args.base_url, args.admin_user, args.admin_password, evidence))
        code = 0
    except Exception as exc:  # any failure is a failed qualification, recorded as such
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
