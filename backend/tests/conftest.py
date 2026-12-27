"""Shared pytest fixtures for the Hangar backend test suite.

Each test gets a fresh, seeded SQLite database in a temp file. The required
fail-closed env vars (``HANGAR_ACCESS_MODE``, ``HANGAR_SECRET_KEY``,
``HANGAR_DATABASE_URL``) are set per-test via monkeypatch so the app factory's
startup gate is satisfied. The engine/sessionmaker singletons are reset between
tests so each gets its own DB.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from githubkit.cache import DEFAULT_CACHE_STRATEGY

from hangar.config import Settings, set_settings
from hangar.persistence.db import get_sessionmaker, reset_engine
from hangar.providers.github.adapter import clear_app_token_stores

# A single Fernet key reused across the session keeps credential round-trips stable.
_FERNET_KEY = Fernet.generate_key().decode()


def _run_sync(coro) -> None:
    """Run a coroutine to completion from sync fixture/test code.

    On Python 3.12+ ``asyncio.get_event_loop()`` no longer implicitly creates a
    loop, so use a fresh loop explicitly.
    """
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture(autouse=True)
def _fresh_github_token_cache() -> Iterator[None]:
    """Each test starts with githubkit's process-wide token cache empty (#214).

    githubkit caches App JWTs and installation tokens in a module-level memory cache keyed
    by app and installation, so a test that interrogates with the same fixture connection
    as an earlier one would get the earlier test's token and never call the mocked token
    endpoint: an assertion about App auth would then pass or fail by test order. Hangar's own
    App clients keep their tokens in per-key stores (``app_token_store``), emptied alike.
    """
    DEFAULT_CACHE_STRATEGY.cleanup()
    clear_app_token_stores()
    yield
    DEFAULT_CACHE_STRATEGY.cleanup()
    clear_app_token_stores()


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path) -> Iterator[None]:
    """Set required env, re-read settings, and reset the DB engine per test."""
    db_path = tmp_path / "hangar-test.db"
    # Canonical selector; the legacy one is cleared so a test choosing another mode via
    # Settings(access_mode_select=...) is never ambiguous with an inherited legacy value.
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "disabled")
    monkeypatch.delenv("HANGAR_FORWARD_AUTH", raising=False)
    monkeypatch.delenv("HANGAR_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.delenv("HANGAR_SESSION_SECRET", raising=False)
    monkeypatch.setenv("HANGAR_SECRET_KEY", _FERNET_KEY)
    monkeypatch.setenv("HANGAR_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("HANGAR_SEED_DEMO_DATA", "true")
    # Loopback bind + no public-bind so validate_startup never trips the bind gate.
    monkeypatch.setenv("HANGAR_HOST", "127.0.0.1")
    monkeypatch.delenv("HANGAR_TRUSTED_PROXY_CIDR", raising=False)
    monkeypatch.delenv("HANGAR_TRUSTED_PROXY_SECRET", raising=False)
    monkeypatch.delenv("HANGAR_FORWARD_AUTH_ALLOWED_USER", raising=False)
    monkeypatch.delenv(
        "HANGAR_BULK_WRITES", raising=False
    )  # the beta default (off) unless a test opts in
    # Spec 012: agent fix PRs are off by default; tests opt in explicitly.
    for name in (
        "HANGAR_AGENT_FIX_PR",
        "HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY",
        "HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY",
        # The service token is opt-in; a developer's own value must never reach a test.
        "HANGAR_AGENT_SERVICE_TOKEN",
        "HANGAR_AGENT_SERVICE_TOKEN_VERIFY",
    ):
        monkeypatch.delenv(name, raising=False)
    # Clear any inherited Postgres selection so the per-test SQLite URL above wins —
    # get_engine() resolves via effective_database_url, which HANGAR_POSTGRES_HOST
    # would otherwise override (pointing the suite at a real/absent Postgres).
    for _pg in ("HOST", "PORT", "DB", "USER", "PASSWORD", "SSLMODE"):
        monkeypatch.delenv(f"HANGAR_POSTGRES_{_pg}", raising=False)

    set_settings(Settings())
    _run_sync(reset_engine())
    # Process-local failed-authentication budget (keyed per peer): every test starts empty.
    from hangar.auth.agent_tokens import auth_failure_limiter

    auth_failure_limiter.reset()
    yield
    auth_failure_limiter.reset()
    _run_sync(reset_engine())


@pytest.fixture
def client() -> Iterator[TestClient]:
    """A TestClient bound to a fresh app (runs lifespan → seeds the DB)."""
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
async def session() -> AsyncIterator:
    """An async session against the (already-created) per-test DB.

    Note: use the ``client`` fixture first if you need the seeded fixtures; the
    lifespan is what runs ``create_all`` + seed.
    """
    from hangar.persistence.db import create_all

    await create_all()
    sm = get_sessionmaker()
    async with sm() as s:
        yield s
