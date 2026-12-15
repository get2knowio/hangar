"""Shared doubles for the spec 006 sync tests: a scriptable provider and DB helpers.

The fake provider implements the real ``RepoProvider`` discovery/interrogation surface, so
the tests drive the production ``SyncService`` end to end against a real (per-test SQLite)
database. Respx-backed adapter tests live alongside; this double keeps orchestration tests
independent of any one platform's payloads.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from hangar.domain.models import ProviderConnection, Repo
from hangar.persistence.db import create_all, get_sessionmaker
from hangar.persistence.models import ConnectionRow, RemediationRow, RepoRow
from hangar.providers.base import DiscoveredRepo, Discovery, ProviderRateLimited, count_request
from hangar.services import connections as conn_service


class FakeProvider:
    """Discovery + interrogation scripted per test. Every call is counted as one request."""

    provider_type = "github"
    default_auth_mode = "fake"

    def __init__(self) -> None:
        self.listing: list[DiscoveredRepo] = []
        self.complete = True
        self.discover_error: Exception | None = None
        # repo -> "ok" | "none" (unreadable) | "error" | "rate_limit" | callable(previous)
        self.behavior: dict[str, object] = {}
        self.interrogated: list[str] = []
        self.calls = 0
        self.on_interrogate: Callable[[str], object] | None = None

    def set_repos(self, *names: str, archived: tuple[str, ...] = ()) -> None:
        self.listing = [
            DiscoveredRepo(name=n, provider_id=f"id-{n}", archived=n in archived) for n in names
        ]

    async def discover_repos(self, connection: ProviderConnection) -> Discovery:
        self.calls += 1
        count_request()
        if self.discover_error is not None:
            raise self.discover_error
        return Discovery(list(self.listing), complete=self.complete)

    async def list_repos(self, connection: ProviderConnection) -> list[str]:
        return [r.name for r in (await self.discover_repos(connection)).repos]

    async def interrogate(
        self, connection: ProviderConnection, repo_ref: str, *, previous: Repo | None = None
    ) -> Repo | None:
        self.calls += 1
        count_request()
        self.interrogated.append(repo_ref)
        if self.on_interrogate is not None:
            await self.on_interrogate(repo_ref)  # type: ignore[misc]
        b = self.behavior.get(repo_ref, "ok")
        if b == "none":
            return None
        if b == "error":
            raise RuntimeError(f"boom on {repo_ref}")
        if b == "rate_limit":
            raise ProviderRateLimited("quota", retry_after_seconds=1800)
        if callable(b):
            return b(previous)  # type: ignore[no-any-return]
        return Repo(
            id=repo_ref,
            connection_id=connection.id,
            description=f"fresh {repo_ref}",
            open_prs=0,
            evaluated=["description"],
        )


async def add_live_connection(label: str = "gh:acme", owner: str = "acme") -> str:
    await create_all()
    async with get_sessionmaker()() as session:
        conn = await conn_service.add_connection(
            session,
            provider_type="github",
            label=label,
            scope="org",
            credential="ghp_faketoken",
            owner=owner,
        )
        await session.commit()
        return conn.id


async def put_repo(connection_id: str, name: str, **fields: object) -> None:
    async with get_sessionmaker()() as session:
        row = RepoRow(
            id=name,
            connection_id=connection_id,
            description=f"cached {name}",
            fails=[],
            unknowns=[],
            alerts={},
            evaluated=["description"],
            last_evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        for k, v in fields.items():
            setattr(row, k, v)
        session.add(row)
        await session.commit()


async def put_remediation(connection_id: str, repo_id: str, check_id: str = "license") -> None:
    async with get_sessionmaker()() as session:
        session.add(
            RemediationRow(
                connection_id=connection_id,
                repo_id=repo_id,
                check_id=check_id,
                kind="config_pr",
                state="pending",
                pr_number=3,
                pr_url="https://example.invalid/pr/3",
            )
        )
        await session.commit()


async def repo_row(connection_id: str, name: str) -> RepoRow | None:
    async with get_sessionmaker()() as session:
        return await session.get(RepoRow, (name, connection_id))


async def repo_names(connection_id: str) -> set[str]:
    from sqlalchemy import select

    async with get_sessionmaker()() as session:
        rows = await session.execute(
            select(RepoRow.id).where(RepoRow.connection_id == connection_id)
        )
        return {n for (n,) in rows.all()}


async def connection_row(connection_id: str) -> ConnectionRow:
    async with get_sessionmaker()() as session:
        row = await session.get(ConnectionRow, connection_id)
        assert row is not None
        return row
