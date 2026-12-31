"""Shared helpers for the spec-008 agent-channel suites (not a test module)."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import uvicorn
from fastapi.testclient import TestClient

from hangar.auth.agent_tokens import limiter
from hangar.config import Settings, set_settings
from hangar.services.agent_fix_pr import preview_limiter


@contextmanager
def agent_app(monkeypatch: Any, *, peer: str | None = None, **env: str) -> Iterator[TestClient]:
    """A seeded app with the agent channel enabled (plus any extra HANGAR_* env).

    ``peer`` is the direct peer address the test client connects from (TestClient's default is
    the host name ``testclient``, which is not an IP address)."""
    monkeypatch.setenv("HANGAR_AGENT_ACCESS", "true")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    set_settings(Settings())
    limiter.reset()
    preview_limiter.reset()
    from hangar.main import create_app

    client = (
        TestClient(create_app()) if peer is None else TestClient(create_app(), client=(peer, 50000))
    )
    with client as c:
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


class LiveHangar:
    """Hangar served by uvicorn on a pre-bound ephemeral loopback socket (real HTTP)."""

    def __init__(self) -> None:
        from hangar.main import create_app

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        # proxy_headers off, as the launcher sets it (hangar.__main__.server_options): the app
        # applies HANGAR_FORWARDED_ALLOW_IPS itself, after recording the direct peer.
        config = uvicorn.Config(
            create_app(), log_level="warning", lifespan="on", proxy_headers=False
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True
        )

    def __enter__(self) -> LiveHangar:
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.sock.close()
