"""The version is single-sourced (spec 005 FR-003).

Regression: the API reported ``0.1.0`` while the package, the SPA and the release said
``0.3.11``. The release gate compares the tag with these, and the packaged smoke compares the
running image's reported version with the tag.
"""

from __future__ import annotations

import json
import tomllib
from importlib.metadata import version
from pathlib import Path

import hangar
from hangar.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]


def _pyproject() -> dict:
    with (REPO_ROOT / "backend" / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)["project"]


def test_package_version_is_the_installed_metadata() -> None:
    assert hangar.__version__ == version("hangar")


def test_api_reports_the_package_version() -> None:
    app = create_app()
    assert app.version == hangar.__version__
    assert app.openapi()["info"]["version"] == hangar.__version__
    assert app.version != "0.1.0"


def test_static_backend_version_matches_metadata_and_frontend() -> None:
    project = _pyproject()
    frontend = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())["version"]
    if "version" in project.get("dynamic", []):  # hatch-vcs (PR #152): derived from the tag
        return
    assert project["version"] == hangar.__version__
    assert frontend == project["version"]
