"""The packaged-journey runner (spec 014): it runs the guide's own blocks, substitutes only what
the contract names, and fails on a guide that drifts from the contract.

The Docker-backed run itself is the `first-run` CI workflow; here the extraction and
substitution logic is pinned, and the two blocks that need no daemon (fetch, env) are executed
for real in an empty directory.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "run_journey", _ROOT / "scripts" / "quickstart" / "run_journey.py"
)
assert _spec and _spec.loader
rj = importlib.util.module_from_spec(_spec)
sys.modules["run_journey"] = rj
_spec.loader.exec_module(rj)


def _guide() -> str:
    return (_ROOT / "docs" / "quickstart.md").read_text()


def test_extracts_every_step_from_the_guide() -> None:
    blocks = rj.extract_blocks(_guide())
    assert tuple(blocks) == rj.STEPS
    assert blocks["up"].strip() == "docker compose up -d --wait"


def test_a_missing_or_reordered_marker_fails() -> None:
    text = _guide()
    with pytest.raises(rj.JourneyError, match="markers"):
        rj.extract_blocks(text.replace("<!-- journey:health -->\n", ""))
    swapped = (
        text.replace("journey:up -->", "journey:TMP -->")
        .replace("journey:env -->", "journey:up -->")
        .replace("journey:TMP -->", "journey:env -->")
    )
    with pytest.raises(rj.JourneyError, match="markers"):
        rj.extract_blocks(swapped)


def test_a_marker_without_its_block_fails() -> None:
    text = _guide().replace("<!-- journey:health -->\n```sh", "<!-- journey:health -->\n\n```sh")
    with pytest.raises(rj.JourneyError, match="health"):
        rj.extract_blocks(text)


def test_s1_rewrites_only_the_tag_url(tmp_path: Path) -> None:
    fetch = rj.extract_blocks(_guide())["fetch"]
    out = rj.substitute_fetch(fetch, tmp_path)
    assert rj.TAG_URL not in out
    assert f'base="{tmp_path.resolve().as_uri()}/deploy/quickstart"' in out
    # Everything else is the guide's text, byte for byte.
    assert out.replace(tmp_path.resolve().as_uri() + "/", rj.TAG_URL) == fetch
    with pytest.raises(rj.JourneyError):
        rj.substitute_fetch("curl -fsSLO https://example.com/compose.yaml\n", tmp_path)


def test_blocks_never_inherit_hangar_or_compose_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HANGAR_ACCESS_MODE", "forward-auth")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")
    monkeypatch.setenv("COMPOSE_FILE", "elsewhere.yaml")
    env = rj.block_env("hangar:journey")
    assert env["HANGAR_IMAGE"] == "hangar:journey"
    assert not [k for k in env if k.startswith("COMPOSE_")]
    assert [k for k in env if k.startswith("HANGAR_")] == ["HANGAR_IMAGE"]
    assert env["PATH"] == os.environ["PATH"]


def _bash(body: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", body],
        cwd=cwd,
        env=rj.block_env("hangar:journey"),
        capture_output=True,
        text=True,
    )


def test_fetch_and_env_blocks_run_in_an_empty_directory(tmp_path: Path) -> None:
    blocks = rj.extract_blocks(_guide())
    res = _bash(rj.substitute_fetch(blocks["fetch"], _ROOT), tmp_path)
    assert res.returncode == 0, res.stderr
    for name in ("compose.yaml", "demo.compose.yaml"):
        assert (tmp_path / name).read_bytes() == (
            _ROOT / "deploy" / "quickstart" / name
        ).read_bytes()

    res = _bash(blocks["env"], tmp_path)
    assert res.returncode == 0, res.stderr
    lines = dict(line.split("=", 1) for line in (tmp_path / ".env").read_text().splitlines())
    assert lines["HANGAR_ACCESS_MODE"] == "disabled"
    Fernet(lines["HANGAR_SECRET_KEY"].encode())  # a valid key, generated without Python

    # Running the step again keeps the key that encrypts stored credentials.
    before = (tmp_path / ".env").read_text()
    res = _bash(blocks["env"], tmp_path)
    assert res.returncode == 0 and "keeping it" in res.stdout
    assert (tmp_path / ".env").read_text() == before
