#!/usr/bin/env python3
"""Run the quickstart guide as written, against a packaged image (spec 014).

The guide's command blocks (`docs/quickstart.md`, each preceded by `<!-- journey:<step> -->`)
are extracted and executed in an empty temporary directory, in the order a maintainer follows
them, with the packaged Playwright journey driving the UI between them. Two substitutions are
made and recorded in the report; nothing else in a block is altered:

  S1  the `fetch` block downloads from this checkout (file://) instead of the release tag,
      which does not exist before the release is cut;
  S2  HANGAR_IMAGE is exported to every block, so the Compose files run the image under test.

Usage:
  scripts/quickstart/run_journey.py --image REF [--report-dir DIR] [--keep] [--skip-ui]

Requires docker with Compose >= 2.24, curl, openssl and bash; unless --skip-ui, node with the
frontend's devDependencies installed and `npx playwright install chromium` done. Refuses to run
when a `hangar` or `hangar-demo` Compose project already has a volume on this daemon, because
cleanup deletes both projects' volumes. See specs/014-first-run-journey/contracts/journey.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GUIDE = REPO_ROOT / "docs" / "quickstart.md"
FRONTEND = REPO_ROOT / "frontend"

# Document order of the marked blocks; a missing, extra or reordered marker fails the run.
STEPS = ("fetch", "demo-up", "leave-demo", "env", "up", "health", "restart")
TAG_URL = "https://raw.githubusercontent.com/get2knowio/hangar/v$HANGAR_VERSION/"
BUDGET_SECONDS = 600.0
LIVE_URL = "http://127.0.0.1:8000"
DEMO_URL = "http://127.0.0.1:8001"
VOLUMES = ("hangar_data", "hangar-demo_data")

_BLOCK = re.compile(r"<!-- journey:([a-z-]+) -->\n```sh\n(.*?)```", re.S)
_MARKER = re.compile(r"<!-- journey:([a-z-]+) -->")


class JourneyError(Exception):
    """A step of the journey failed; the message says which and why."""


def extract_blocks(text: str) -> dict[str, str]:
    """The guide's runnable blocks by step, validated against the contract's step list."""
    markers = _MARKER.findall(text)
    if tuple(markers) != STEPS:
        raise JourneyError(f"guide markers are {markers}, expected {list(STEPS)} in that order")
    blocks = dict(_BLOCK.findall(text))
    unbound = [s for s in STEPS if s not in blocks]
    if unbound:
        raise JourneyError(f"marker not directly followed by a ```sh block: {unbound}")
    return blocks


def substitute_fetch(block: str, checkout: Path) -> str:
    """S1: download from the checkout instead of the (not yet published) release tag."""
    if block.count(TAG_URL) != 1:
        raise JourneyError(f"fetch block must contain {TAG_URL!r} exactly once")
    return block.replace(TAG_URL, checkout.resolve().as_uri() + "/")


def block_env(image: str) -> dict[str, str]:
    """The environment every block runs with: the caller's, minus any Hangar or Compose
    setting that could change what the guide does, plus S2."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("HANGAR_", "COMPOSE_")) and k != "DOCKER_DEFAULT_PLATFORM"
    }
    env["HANGAR_IMAGE"] = image
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str], log: Path) -> int:
    with log.open("ab") as out:
        out.write(f"\n$ {' '.join(cmd)}\n".encode())
        out.flush()
        return subprocess.run(
            cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT
        ).returncode


def _volume_exists(name: str) -> bool:
    return (
        subprocess.run(
            ["docker", "volume", "inspect", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def _health(url: str) -> dict:
    """The detailed health (access mode, connections); the root /health is liveness only."""
    with urllib.request.urlopen(f"{url}/api/v1/health", timeout=10) as res:  # noqa: S310 (loopback)
        return json.loads(res.read())


class Journey:
    def __init__(self, image: str, report_dir: Path, skip_ui: bool) -> None:
        self.image = image
        self.report_dir = report_dir
        self.skip_ui = skip_ui
        self.log = report_dir / "journey.log"
        self.steps: list[dict] = []
        self.started = time.monotonic()
        self.demo_useful: float | None = None
        self.workdir = Path(tempfile.mkdtemp(prefix="hangar-quickstart-"))
        self.env = block_env(image)

    def _record(self, step: str, began: float, code: int) -> None:
        self.steps.append(
            {"step": step, "seconds": round(time.monotonic() - began, 1), "exit": code}
        )
        print(f"JOURNEY {'PASS' if code == 0 else 'FAIL'} {step}", flush=True)
        if code != 0:
            raise JourneyError(f"step '{step}' exited {code} (see {self.log})")

    def block(self, step: str, body: str) -> None:
        began = time.monotonic()
        code = _run(
            ["bash", "-euo", "pipefail", "-c", body], cwd=self.workdir, env=self.env, log=self.log
        )
        self._record(step, began, code)

    def ui(self, phase: str) -> None:
        if self.skip_ui:
            return
        began = time.monotonic()
        env = dict(os.environ)
        env.update(
            HANGAR_JOURNEY_PHASE=phase,
            HANGAR_JOURNEY_DEMO_URL=DEMO_URL,
            HANGAR_JOURNEY_LIVE_URL=LIVE_URL,
            HANGAR_JOURNEY_OUTPUT=str(self.report_dir / f"playwright-{phase}"),
        )
        cmd = ["npx", "playwright", "test", "--config", "playwright.journey.config.ts"]
        code = _run(cmd, cwd=FRONTEND, env=env, log=self.log)
        self._record(f"ui:{phase}", began, code)

    def verify(self) -> None:
        began = time.monotonic()
        problems = []
        if _volume_exists("hangar-demo_data"):
            problems.append("leaving the demo did not remove hangar-demo_data")
        if not _volume_exists("hangar_data"):
            problems.append("the real instance's volume hangar_data is gone")
        try:
            health = _health(LIVE_URL)
            if health.get("status") not in ("ok", "degraded"):
                problems.append(f"live /api/v1/health status {health.get('status')!r}")
            if health.get("access_mode") != "disabled":
                problems.append(
                    f"live access mode {health.get('access_mode')!r}, expected the guide's"
                )
            if not self.skip_ui and not health.get("connections"):
                problems.append(
                    "the connection added in the live phase did not survive the restart"
                )
        except OSError as exc:
            problems.append(f"live /api/v1/health unreachable after leaving the demo: {exc}")
        with self.log.open("a") as out:
            out.write(f"\nverify: {problems or 'ok'}\n")
        self._record("verify", began, 1 if problems else 0)

    def cleanup(self) -> None:
        for compose in ("demo.compose.yaml", "compose.yaml"):
            if (self.workdir / compose).exists():
                _run(
                    ["docker", "compose", "-f", compose, "down", "-v", "--remove-orphans"],
                    cwd=self.workdir,
                    env=self.env,
                    log=self.log,
                )

    def capture_logs(self) -> None:
        for compose in ("demo.compose.yaml", "compose.yaml"):
            if (self.workdir / compose).exists():
                _run(
                    ["docker", "compose", "-f", compose, "logs", "--no-color"],
                    cwd=self.workdir,
                    env=self.env,
                    log=self.log,
                )

    def run(self, blocks: dict[str, str]) -> None:
        self.block("fetch", substitute_fetch(blocks["fetch"], REPO_ROOT))
        self.block("demo-up", blocks["demo-up"])
        self.ui("demo")
        self.demo_useful = round(time.monotonic() - self.started, 1)
        if self.demo_useful >= BUDGET_SECONDS:
            raise JourneyError(
                f"empty directory to a useful demo took {self.demo_useful} s (budget {BUDGET_SECONDS:.0f} s)"
            )
        self.block("env", blocks["env"])
        self.block("up", blocks["up"])
        self.block("health", blocks["health"])
        self.ui("live")
        self.block("restart", blocks["restart"])
        self.ui("restart")
        self.block("leave-demo", blocks["leave-demo"])
        self.verify()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--image", required=True, help="image reference under test")
    parser.add_argument("--report-dir", default="journey-report", type=Path)
    parser.add_argument(
        "--keep", action="store_true", help="leave both projects running afterwards"
    )
    parser.add_argument(
        "--skip-ui", action="store_true", help="run the guide without the Playwright phases"
    )
    args = parser.parse_args(argv)

    report_dir: Path = args.report_dir.resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    journey = Journey(args.image, report_dir, args.skip_ui)
    failed: str | None = None
    try:
        blocks = extract_blocks(GUIDE.read_text())
        existing = [v for v in VOLUMES if _volume_exists(v)]
        if existing:
            raise JourneyError(
                f"refusing to run: volume(s) {existing} already exist and cleanup would delete them"
            )
        journey.run(blocks)
    except JourneyError as exc:
        failed = str(exc)
        print(f"JOURNEY FAIL {failed}", file=sys.stderr, flush=True)
        journey.capture_logs()
    finally:
        if not args.keep:
            journey.cleanup()
        report = {
            "result": "fail" if failed else "pass",
            "image": args.image,
            "substitutions": [
                f"S1 fetch: {TAG_URL} -> {REPO_ROOT.as_uri()}/",
                f"S2 HANGAR_IMAGE={args.image}",
            ],
            "ui": not args.skip_ui,
            "steps": journey.steps,
            "demo_useful_seconds": journey.demo_useful,
            "budget_seconds": BUDGET_SECONDS,
            "failed_step": failed,
            "workdir": str(journey.workdir),
            "finished_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
        (report_dir / "journey-report.json").write_text(json.dumps(report, indent=2) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
