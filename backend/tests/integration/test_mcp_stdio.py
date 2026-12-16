"""The real stdio adapter end to end (spec 008 SC-001, SC-002, SC-004).

Spawns ``python -m hangar.mcp`` as a subprocess, speaks MCP to it over stdio with the SDK's
own client, and lets it call a live Hangar (uvicorn on an ephemeral loopback port) with a
scoped agent token. Demo/fixture data only: no provider account is involved.

Set ``HANGAR_WRITE_TRANSCRIPT=1`` to regenerate the sanitized transcript at
``specs/008-agent-mcp-readonly/contracts/transcript.md``.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters, stdio_client

from tests.integration.agent_support import agent_app, issue

ROOT = Path(__file__).resolve().parents[3]
TRANSCRIPT = ROOT / "specs" / "008-agent-mcp-readonly" / "contracts" / "transcript.md"


class _LiveHangar:
    """Hangar served by uvicorn on a pre-bound ephemeral loopback socket."""

    def __init__(self) -> None:
        from hangar.main import create_app

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        config = uvicorn.Config(create_app(), log_level="warning", lifespan="on")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True
        )

    def __enter__(self) -> _LiveHangar:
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


def _adapter(url: str, token_file: Path) -> StdioServerParameters:
    env = {
        "HANGAR_MCP_URL": url,
        "HANGAR_MCP_TOKEN_FILE": str(token_file),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
    }
    return StdioServerParameters(command=sys.executable, args=["-m", "hangar.mcp"], env=env)


class _Recorder:
    def __init__(self, secrets: list[str]) -> None:
        self.secrets = secrets
        self.steps: list[str] = []

    def _clean(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "<redacted>")
        text = re.sub(r"\d{4}-\d{2}-\d{2}T[0-9:.]+(\+00:00|Z)?", "<timestamp>", text)
        text = re.sub(r"\b(ev|pv)_[0-9a-f]{16,24}\b", r"\1_<id>", text)
        text = re.sub(r"\bvf_[0-9a-f]{16}\b", "vf_<id>", text)
        return re.sub(r"\bat_[0-9a-f]{12}\b", "at_<id>", text)

    def add(self, title: str, request: Any, result: Any) -> None:
        body = json.dumps(result, indent=2, sort_keys=False)
        if len(body) > 4000:
            body = body[:4000] + "\n… (truncated for the transcript)"
        self.steps.append(
            f"### {title}\n\n```json\n{self._clean(json.dumps(request, indent=2))}\n```\n\n"
            f"```json\n{self._clean(body)}\n```\n"
        )


def _structured(result: Any) -> dict[str, Any]:
    assert result.structuredContent is not None
    return result.structuredContent


@pytest.fixture
def hangar(monkeypatch):
    with agent_app(monkeypatch) as c, _LiveHangar() as live:
        yield c, live


def test_an_agent_diagnoses_and_verifies_one_repo_over_stdio(hangar, tmp_path) -> None:
    api, live = hangar
    token, info = issue(api, ["gh-main"], scopes=["findings:read", "verify"])
    token_file = tmp_path / "agent-token"
    token_file.write_text(token)
    rec = _Recorder([token, live.url])

    async def session() -> None:
        async with (
            stdio_client(_adapter(live.url, token_file)) as (read, write),
            ClientSession(read, write, read_timeout_seconds=timedelta(seconds=60)) as client,
        ):
            init = await client.initialize()
            assert "verified_pass" in (init.instructions or "")
            tools = (await client.list_tools()).tools
            assert [t.name for t in tools] == [
                "hangar_resolve_repo",
                "hangar_list_findings",
                "hangar_get_fix_plan",
                "hangar_verify_fix",
            ]
            rec.add(
                "tools/list",
                {"method": "tools/list"},
                [{"name": t.name, "readOnlyHint": t.annotations.readOnlyHint} for t in tools],
            )

            args: dict[str, Any] = {"remote_url": "git@github.com:get2knowio/get2know-web.git"}
            res = await client.call_tool("hangar_resolve_repo", args)
            assert not res.isError, res
            repo = _structured(res)
            assert (repo["connection_id"], repo["repo_id"]) == ("gh-main", "get2know-web")
            rec.add("hangar_resolve_repo", args, repo)

            args = {"connection_id": "gh-main", "repo_id": "get2know-web"}
            page = _structured(await client.call_tool("hangar_list_findings", args))
            fails = [f["check_id"] for f in page["findings"]]
            assert "security_md" in fails and page["simulated"] is True
            assert page["compliance_established"] is False
            rec.add("hangar_list_findings", args, page)

            # SC-003 through the real adapter: same answer as the UI's repo detail.
            ui = api.get("/api/v1/repos/gh-main/get2know-web").json()
            ui_fails = sorted(
                c["id"]
                for g in ui["check_groups"]
                for c in g["checks"]
                if c["determination"] == "fail"
            )
            assert sorted(fails) == ui_fails

            args = {
                "connection_id": "gh-main",
                "repo_id": "get2know-web",
                "check_id": "security_md",
                "evaluation_id": page["evaluation_id"],
            }
            plan = _structured(await client.call_tool("hangar_get_fix_plan", args))
            assert plan["kind"] == "config_pr" and plan["handoff"]["to_operator"] is False
            assert plan["plan_id"] is None and plan["diff_preview"] is None
            rec.add("hangar_get_fix_plan", args, plan)

            args = {
                "connection_id": "gh-main",
                "repo_id": "get2know-web",
                "check_ids": ["security_md"],
            }
            started = _structured(await client.call_tool("hangar_verify_fix", args))
            vid = started["verification_id"]
            rec.add("hangar_verify_fix (start)", args, started)
            poll = {
                "connection_id": "gh-main",
                "repo_id": "get2know-web",
                "check_ids": ["security_md"],
                "verification_id": vid,
            }
            v = started
            for _ in range(50):
                if v["status"] != "pending":
                    break
                await anyio.sleep(0.1)
                v = _structured(await client.call_tool("hangar_verify_fix", poll))
            # The demo read changes nothing upstream: honestly not verified, and simulated.
            assert (v["status"], v["outcome"], v["simulated"]) == (
                "completed",
                "not_verified",
                True,
            )
            assert v["checks"][0]["verdict"] == "still_failing"
            rec.add("hangar_verify_fix (poll)", poll, v)

            # A second read inside the cooldown is refused with a structured error.
            res = await client.call_tool("hangar_verify_fix", args)
            assert res.isError and _structured(res)["code"] == "rate_limited"
            rec.add("hangar_verify_fix (cooldown)", args, _structured(res))

            # Bad arguments never reach Hangar. The write tool (spec 012) is not listed for
            # this token (no fix:pr scope), and an unknown tool is refused locally.
            assert "hangar_open_fix_pr" not in [t.name for t in (await client.list_tools()).tools]
            res = await client.call_tool("hangar_open_fix_pr", {})
            assert res.isError and _structured(res)["code"] == "invalid_arguments"
            res = await client.call_tool("hangar_delete_repo", {})
            assert res.isError and _structured(res)["code"] == "unknown_tool"

            # The operator revokes the token mid-session: the next call fails closed and the
            # tool list empties without restarting the agent.
            assert api.delete(f"/api/v1/access/agent-tokens/{info['id']}").status_code == 200
            args = {"connection_id": "gh-main", "repo_id": "get2know-web"}
            res = await client.call_tool("hangar_list_findings", args)
            assert res.isError and _structured(res)["code"] == "invalid_token"
            rec.add("hangar_list_findings (after revocation)", args, _structured(res))
            assert (await client.list_tools()).tools == []

    anyio.run(session)

    text = "\n".join(rec.steps)
    assert token not in text
    if os.environ.get("HANGAR_WRITE_TRANSCRIPT") == "1":
        TRANSCRIPT.write_text(
            "# Sanitized MCP transcript (spec 008)\n\n"
            "Generated by `backend/tests/integration/test_mcp_stdio.py` with "
            "`HANGAR_WRITE_TRANSCRIPT=1`: the real `python -m hangar.mcp` stdio adapter, "
            "driven by the MCP SDK's `ClientSession`, against a live Hangar serving **demo/fixture "
            "data** (`simulated: true`). No provider account was involved; this is not the "
            "real-repository acceptance demo. Tokens, URLs, timestamps and ids are "
            "redacted.\n\n" + text
        )


def test_the_adapter_refuses_to_start_with_a_rejected_token(hangar, tmp_path) -> None:
    api, live = hangar
    token, info = issue(api, ["gh-main"])
    api.delete(f"/api/v1/access/agent-tokens/{info['id']}")
    token_file = tmp_path / "agent-token"
    token_file.write_text(token)
    import subprocess

    params = _adapter(live.url, token_file)
    proc = subprocess.run(
        [params.command, *params.args],
        env=params.env,
        input="",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 2
    assert "invalid_token" in proc.stderr and token not in proc.stderr
