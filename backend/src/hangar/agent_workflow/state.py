"""Where the workflow keeps its files: always outside the target checkout (spec 010 FR-002)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

from hangar.agent_workflow.models import Run

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class StateError(Exception):
    """The state directory is unusable (e.g. inside the checkout)."""


def default_state_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("HANGAR_FIX_STATE_DIR"):
        return Path(env["HANGAR_FIX_STATE_DIR"]).expanduser()
    if env.get("XDG_STATE_HOME"):
        return Path(env["XDG_STATE_HOME"]).expanduser() / "hangar-fix"
    return Path.home() / ".local" / "state" / "hangar-fix"


def is_within(path: Path, root: Path) -> bool:
    p, r = path.resolve(), root.resolve()
    return p == r or r in p.parents


def check_outside(state_dir: Path, checkout: Path) -> None:
    if is_within(state_dir, checkout):
        raise StateError(
            f"refused[state-in-checkout]: the state directory {state_dir} is inside the checkout; "
            "the workflow never writes files into the target repository. Pass --state-dir "
            "elsewhere."
        )


def safe(part: str) -> str:
    cleaned = _SAFE.sub("_", part).strip("._")
    return cleaned or "_"


class RunStore:
    """``<state>/<checkout-key>/run.json`` plus the run's artefacts."""

    def __init__(self, state_dir: Path, checkout: Path) -> None:
        check_outside(state_dir, checkout)
        self.root = state_dir / safe(str(checkout.resolve()).strip("/").replace("/", "_"))

    @property
    def run_file(self) -> Path:
        return self.root / "run.json"

    @property
    def worktree(self) -> Path:
        return self.root / "worktree"

    def path(self, name: str) -> Path:
        return self.root / name

    def exists(self) -> bool:
        return self.run_file.is_file()

    def load(self) -> Run:
        if not self.exists():
            raise StateError(
                "No workflow run for this checkout. Start one with `hangar-fix start --mode …`."
            )
        return Run.model_validate_json(self.run_file.read_text())

    def save(self, run: Run) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.run_file.with_suffix(".tmp")
        tmp.write_text(run.model_dump_json(indent=2))
        tmp.replace(self.run_file)

    def write(self, name: str, text: str) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path(name)
        target.write_text(text)
        return target

    def write_json(self, name: str, data: object) -> Path:
        return self.write(name, json.dumps(data, indent=2, default=str) + "\n")
