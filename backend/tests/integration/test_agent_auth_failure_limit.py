"""Failed bearer authentication on the agent paths is bounded per peer (review of PR #308).

A long-lived service token (``HANGAR_AGENT_SERVICE_TOKEN``) must not be guessable at line rate:
after ``AUTH_FAILURE_LIMIT`` refused tokens in ``AUTH_FAILURE_WINDOW_SECONDS`` from one address,
that address is answered 429 (with ``Retry-After``) on ``/mcp`` and ``/api/v1/agent/`` for the
rest of the window, before any token is checked. Successful requests never count, other
addresses are not affected, and no other route is.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from hangar.auth.agent_tokens import (
    AUTH_FAILURE_LIMIT,
    AUTH_FAILURE_WINDOW_SECONDS,
    FailureLimiter,
    limiter,
)
from tests.integration.agent_support import agent_app, bearer, issue
from tests.integration.test_mcp_http import rpc

SERVICE_TOKEN = "svc-Tk_" + "7f3Q9xLm2Ra8" * 3
WHOAMI = "/api/v1/agent/whoami"
BAD = bearer("svc-Tk_" + "0" * 36)


def _exhaust(c: TestClient) -> None:
    for _ in range(AUTH_FAILURE_LIMIT):
        r = c.get(WHOAMI, headers=BAD)
        assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_token"


def test_failed_authentication_is_throttled_per_peer(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_SERVICE_TOKEN=SERVICE_TOKEN) as c:
        _exhaust(c)
        for r in (c.get(WHOAMI, headers=BAD), rpc(c, "tools/list", token="nope")):
            assert r.status_code == 429, r.text
            assert r.json()["detail"]["code"] == "rate_limited"
            assert 1 <= int(r.headers["Retry-After"]) <= AUTH_FAILURE_WINDOW_SECONDS + 1
        # Once throttled, no token is checked at all — the right one included — so a guesser
        # learns nothing until the window passes.
        assert c.get(WHOAMI, headers=bearer(SERVICE_TOKEN)).status_code == 429
        # Other routes are not affected (disabled mode: the operator UI stays open).
        assert c.get("/api/v1/fleet/overview").status_code == 200
        # Another address is not affected.
        other = TestClient(c.app, client=("203.0.113.7", 40000))
        assert other.get(WHOAMI, headers=bearer(SERVICE_TOKEN)).status_code == 200


def test_successful_requests_never_count(monkeypatch) -> None:
    with agent_app(monkeypatch, HANGAR_AGENT_SERVICE_TOKEN=SERVICE_TOKEN) as c:
        token, _ = issue(c, ["gh-main"])
        for _ in range(AUTH_FAILURE_LIMIT + 10):
            assert c.get(WHOAMI, headers=bearer(SERVICE_TOKEN)).status_code == 200
            limiter.reset()  # the per-token request budget is a different bound
        # The full failure budget is still there, and good tokens pass in between.
        for _ in range(AUTH_FAILURE_LIMIT - 1):
            assert c.get(WHOAMI, headers=BAD).status_code == 401
        assert c.get(WHOAMI, headers=bearer(token)).status_code == 200
        assert c.get(WHOAMI, headers=BAD).status_code == 401
        assert c.get(WHOAMI, headers=BAD).status_code == 429


def test_the_failure_window_slides() -> None:
    fl = FailureLimiter(limit=3, window=60)
    for t in (0.0, 1.0, 2.0):
        assert fl.blocked("p", now=t) is None
        fl.record("p", now=t)
    assert fl.blocked("p", now=3.0) == 58
    assert fl.blocked("q", now=3.0) is None  # per key
    assert fl.blocked("p", now=60.5) is None  # the first failure aged out
    assert fl.blocked("p", now=200.0) is None


def test_the_failure_table_stays_bounded() -> None:
    fl = FailureLimiter(limit=3, window=60)
    for i in range(FailureLimiter._PRUNE_AT * 3):
        fl.record(f"10.0.{i // 256}.{i % 256}", now=1.0)
    assert len(fl._windows) <= FailureLimiter._PRUNE_AT
    # Aged-out windows are dropped first.
    fl = FailureLimiter(limit=3, window=60)
    for i in range(FailureLimiter._PRUNE_AT):
        fl.record(f"k{i}", now=1.0)
    fl.record("late", now=1000.0)
    assert list(fl._windows) == ["late"]
