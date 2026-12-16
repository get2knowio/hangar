"""The no-checkout quickstart (spec 014): version-matched files, an isolated demo, a guide whose
command blocks are the ones the packaged journey runs.

These read the files a maintainer downloads, so a drift between the guide, the Compose files and
the release version fails here rather than on someone's first run.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[3]
_QUICKSTART = _ROOT / "deploy" / "quickstart"
_GUIDE = _ROOT / "docs" / "quickstart.md"
_IMAGE = "ghcr.io/get2knowio/hangar"

# The guide's marked blocks, in document order (contracts/journey.md).
_STEPS = ("fetch", "demo-up", "leave-demo", "env", "up", "health", "restart")


def _version() -> str:
    return tomllib.loads((_ROOT / "backend" / "pyproject.toml").read_text())["project"]["version"]


def _compose(name: str) -> dict:
    return yaml.safe_load((_QUICKSTART / name).read_text())


def _blocks() -> dict[str, str]:
    text = _GUIDE.read_text()
    found = re.findall(r"<!-- journey:([a-z-]+) -->\n```sh\n(.*?)```", text, re.S)
    return dict(found)


def test_release_version_is_the_same_everywhere() -> None:
    version = _version()
    package = json.loads((_ROOT / "frontend" / "package.json").read_text())["version"]
    assert package == version
    for name in ("compose.yaml", "demo.compose.yaml"):
        image = _compose(name)["services"]["hangar"]["image"]
        assert image == f"${{HANGAR_IMAGE:-{_IMAGE}:{version}}}", f"{name}: {image}"
    guide = _GUIDE.read_text()
    assert f"This guide is for **Hangar {version}**" in guide
    assert f"HANGAR_VERSION={version}\n" in _blocks()["fetch"]
    # Every image the guide names is the release's own; no stale tag survives a version bump.
    assert set(re.findall(rf"{re.escape(_IMAGE)}:([0-9][^\s`\"]*)", guide)) == {version}
    env_example = (_ROOT / "deploy" / ".env.example").read_text()
    assert f"#HANGAR_IMAGE={_IMAGE}:{version}\n" in env_example


def test_guide_blocks_are_marked_in_order() -> None:
    text = _GUIDE.read_text()
    markers = re.findall(r"<!-- journey:([a-z-]+) -->", text)
    assert tuple(markers) == _STEPS
    assert set(_blocks()) == set(_STEPS), "every marker must sit directly above a ```sh block"


def test_fetch_downloads_exactly_the_quickstart_files() -> None:
    fetch = _blocks()["fetch"]
    assert (
        'base="https://raw.githubusercontent.com/get2knowio/hangar/v$HANGAR_VERSION/deploy/quickstart"'
        in fetch
    )
    fetched = re.findall(r'curl -fsSLO "\$base/([^"]+)"', fetch)
    assert sorted(fetched) == sorted(p.name for p in _QUICKSTART.iterdir())


def test_demo_is_a_separate_project_that_never_reads_env() -> None:
    demo = _compose("demo.compose.yaml")
    live = _compose("compose.yaml")
    assert demo["name"] == "hangar-demo" and live["name"] == "hangar"
    svc = demo["services"]["hangar"]
    assert "env_file" not in svc, "the demo must never see the real .env (key, credentials)"
    assert svc["container_name"] == "hangar-demo"
    assert svc["ports"] == ["127.0.0.1:8001:8000"]
    assert svc["volumes"] == ["data:/data"] and "data" in demo["volumes"]
    # Literal values: nothing in the shell or a .env can turn the demo into a live instance.
    assert svc["environment"] == {
        "HANGAR_ACCESS_MODE": "disabled",
        "HANGAR_ALLOW_PUBLIC_BIND": "true",
        "HANGAR_SEED_DEMO_DATA": "true",
        "HANGAR_OPERATOR": "demo",
    }


def test_live_instance_takes_its_access_mode_from_env_only() -> None:
    svc = _compose("compose.yaml")["services"]["hangar"]
    assert svc["env_file"] == [".env"]
    assert "HANGAR_ACCESS_MODE" not in svc["environment"], "no access-mode default (fail closed)"
    assert svc["environment"]["HANGAR_SEED_DEMO_DATA"] == "${HANGAR_SEED_DEMO_DATA:-false}"
    assert svc["ports"] == ["127.0.0.1:8000:8000"]
    assert "container_name" not in svc
    assert "healthcheck" in svc, "`up --wait` needs a health check to wait on"


def test_leaving_the_demo_names_only_the_demo_file() -> None:
    blocks = _blocks()
    assert blocks["leave-demo"].strip() == "docker compose -f demo.compose.yaml down -v"
    # No other step deletes volumes: the real instance's data survives every documented command.
    for step, body in blocks.items():
        if step != "leave-demo":
            assert "down -v" not in body and "volume rm" not in body, step


def test_env_step_never_overwrites_an_existing_key() -> None:
    env = _blocks()["env"]
    assert env.startswith("if [ -e .env ]; then")
    assert "HANGAR_ACCESS_MODE=disabled" in env
    assert "HANGAR_SECRET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')" in env
