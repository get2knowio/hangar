"""Hangar — provider-agnostic fleet control plane."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

# Single-sourced from the installed package metadata (backend/pyproject.toml), so the API, the
# image and the release tag report the same version (spec 005 FR-003).
try:
    __version__ = version("hangar")
except PackageNotFoundError:  # pragma: no cover - a source tree with no install
    __version__ = "0.0.0.dev0+unknown"

__all__ = ["__version__"]
