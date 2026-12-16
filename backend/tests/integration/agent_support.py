"""Shared helpers for the spec-008 agent-channel suites (not a test module)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

from hangar.auth.agent_tokens import limiter
from hangar.config import Settings, set_settings
from hangar.services.agent_fix_pr import preview_limiter


@contextmanager
def agent_app(monkeypatch: Any, **env: str) -> Iterator[TestClient]:
    """A seeded app with the agent channel enabled (plus any extra HANGAR_* env)."""
    monkeypatch.setenv("HANGAR_AGENT_ACCESS", "true")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    set_settings(Settings())
    limiter.reset()
    preview_limiter.reset()
    from hangar.main import create_app

    with TestClient(create_app()) as c:
        yield c
    limiter.reset()
    preview_limiter.reset()


def issue(
    client: TestClient,
    connection_ids: list[str],
    *,
    scopes: list[str] | None = None,
    repos: list[dict[str, str]] | None = None,
    days: int = 30,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict]:
    body: dict[str, Any] = {
        "name": "test agent",
        "connection_ids": connection_ids,
        "expires_in_days": days,
    }
    if scopes is not None:
        body["scopes"] = scopes
    if repos is not None:
        body["repos"] = repos
    r = client.post("/api/v1/access/agent-tokens", json=body, headers=headers or {})
    assert r.status_code == 201, r.text
    data = r.json()
    return data["token"], data["info"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def run(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()
