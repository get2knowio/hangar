"""HTTP checks of Hangar's ``/mcp`` endpoint against a running instance (spec 016).

Run by ``scripts/release/smoke_mcp.sh`` against the packaged image, and runnable by hand against
any Hangar started with ``HANGAR_ACCESS_MODE=disabled``, ``HANGAR_AGENT_ACCESS=true`` and
``HANGAR_SEED_DEMO_DATA=true`` on a loopback port::

    python3 scripts/release/smoke_mcp_checks.py --base-url http://127.0.0.1:8116 --report out.json

Standard library only (it runs on the CI host, outside the image). Every check is a real HTTP
request; the report lists the checks that passed and, on failure, the one that failed. The token
it issues is revoked at the end and never written to the report.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any

ACCEPT = "application/json, text/event-stream"


class SmokeError(Exception):
    pass


def _request(
    method: str, url: str, body: Any = None, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, hdrs, raw = resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        status, hdrs, raw = exc.code, dict(exc.headers), exc.read()
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = raw.decode(errors="replace")[:200]
    return status, {k.lower(): v for k, v in hdrs.items()}, parsed


def run(base: str, passed: list[str]) -> None:
    mcp = base.rstrip("/") + "/mcp"

    def check(name: str, ok: bool, detail: Any) -> None:
        if not ok:
            raise SmokeError(f"{name}: {json.dumps(detail)[:400]}")
        passed.append(name)
        print(f"MCP SMOKE PASS {name}", flush=True)

    def rpc(method: str, params: Any = None, token: str | None = None, **extra: str) -> Any:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            msg["params"] = params
        headers = {"Accept": ACCEPT, **extra}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return _request("POST", mcp, msg, headers)

    status, _, body = rpc("tools/list")
    check(
        "no-token-refused",
        status == 401 and isinstance(body, dict) and body["detail"]["code"] == "invalid_token",
        [status, body],
    )

    status, _, body = _request(
        "POST",
        base.rstrip("/") + "/api/v1/access/agent-tokens",
        {
            "name": "packaged smoke",
            "connection_ids": ["gh-main"],
            "scopes": ["findings:read", "verify"],
            "expires_in_days": 1,
        },
    )
    check("token-issued", status == 201 and isinstance(body, dict), [status])
    token, token_id = body["token"], body["info"]["id"]
    try:
        status, hdrs, body = rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "smoke", "version": "1"},
            },
            token,
        )
        check(
            "initialize",
            status == 200
            and body["result"]["serverInfo"]["name"] == "hangar"
            and "mcp-session-id" not in hdrs,
            [status, body],
        )

        status, _, body = rpc("tools/list", token=token)
        names = [t["name"] for t in body["result"]["tools"]] if status == 200 else []
        check(
            "tools-list",
            names
            == [
                "hangar_resolve_repo",
                "hangar_list_findings",
                "hangar_get_fix_plan",
                "hangar_verify_fix",
            ],
            [status, names],
        )

        status, _, body = rpc(
            "tools/call",
            {
                "name": "hangar_list_findings",
                "arguments": {"connection_id": "gh-main", "repo_id": "get2know-web"},
            },
            token,
        )
        result = body.get("result", {}) if isinstance(body, dict) else {}
        sc = result.get("structuredContent") or {}
        check(
            "tools-call",
            status == 200
            and result.get("isError") is False
            and sc.get("repo_id") == "get2know-web"
            and sc.get("simulated") is True,
            [status, result.get("isError"), sc.get("repo_id")],
        )

        status, _, body = rpc("tools/list", token=token, Origin="https://evil.example")
        check("browser-origin-refused", status == 403, [status, body])

        status, hdrs, _ = _request(
            "GET", mcp, headers={"Accept": ACCEPT, "Authorization": f"Bearer {token}"}
        )
        check("get-is-405", status == 405 and hdrs.get("allow") == "POST", [status])
    finally:
        _request("DELETE", base.rstrip("/") + f"/api/v1/access/agent-tokens/{token_id}")

    status, _, body = rpc("tools/list", token=token)
    check("revoked-token-refused", status == 401, [status, body])


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base-url", required=True)
    p.add_argument("--report", default=None)
    args = p.parse_args()
    passed: list[str] = []
    failure: str | None = None
    try:
        run(args.base_url, passed)
    except (SmokeError, KeyError, TypeError, OSError) as exc:
        failure = f"{type(exc).__name__}: {exc}"
        print(f"MCP SMOKE FAIL {failure}", file=sys.stderr, flush=True)
    if args.report:
        with open(args.report, "w") as fh:
            json.dump(
                {
                    "result": "fail" if failure else "pass",
                    "passed": passed,
                    "failure": failure,
                },
                fh,
                indent=2,
            )
    return 1 if failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
