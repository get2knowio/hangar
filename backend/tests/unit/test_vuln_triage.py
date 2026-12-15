"""Tests for ``scripts/release/vuln_triage.py`` (spec 005, FR-010)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "release" / "vuln_triage.py"
TRIAGE = REPO_ROOT / "docs" / "release" / "vulnerability-triage.toml"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hangar_vuln_triage", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vt = _load()
TODAY = dt.date(2026, 12, 15)


def _entry(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "CVE-2026-12345",
        "statement": "Not reachable: the vulnerable parser is never invoked by Hangar.",
        "owner": "@pofallon",
        "recorded": dt.date(2026, 12, 1),
        "expires": dt.date(2027, 2, 1),
    }
    base.update(over)
    return base


def test_committed_triage_file_is_valid() -> None:
    assert vt.main(["check", "--file", str(TRIAGE)]) == 0


def test_valid_entry_is_accepted() -> None:
    entries, problems = vt.validate({"schema_version": 1, "finding": [_entry(package="openssl")]})
    assert problems == []
    assert entries[0].package == "openssl"


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"id": "not an id"}, "id must"),
        ({"statement": "ok"}, "statement"),
        ({"owner": "pofallon"}, "owner"),
        ({"expires": dt.date(2027, 6, 1)}, "at most 90 days"),
        ({"expires": dt.date(2026, 11, 1)}, "after recorded"),
        ({"recorded": "2026-12-01"}, "recorded must be a TOML date"),
        ({"severity": "high"}, "unknown keys"),
    ],
)
def test_invalid_entries_are_rejected(over: dict[str, Any], needle: str) -> None:
    entries, problems = vt.validate({"schema_version": 1, "finding": [_entry(**over)]})
    assert entries == []
    assert any(needle in p for p in problems), problems


def test_missing_field_is_rejected() -> None:
    entry = _entry()
    del entry["owner"]
    _, problems = vt.validate({"schema_version": 1, "finding": [entry]})
    assert any("owner" in p for p in problems)


def test_duplicate_is_rejected() -> None:
    _, problems = vt.validate({"schema_version": 1, "finding": [_entry(), _entry()]})
    assert any("duplicate" in p for p in problems)


def test_expired_entry_is_not_ignored() -> None:
    live = vt.Entry("CVE-2026-1", None, "x" * 20, "@a", dt.date(2026, 12, 1), dt.date(2027, 1, 1))
    gone = vt.Entry("CVE-2026-2", "zlib", "x" * 20, "@a", dt.date(2026, 9, 1), dt.date(2026, 12, 1))
    config = vt.grype_config([live, gone], TODAY)
    assert '"CVE-2026-1"' in config
    assert "CVE-2026-2" not in config


def test_grype_config_with_package_and_empty() -> None:
    entry = vt.Entry("GHSA-abcd-1234", "openssl", "x" * 20, "@a", TODAY, dt.date(2027, 1, 1))
    config = vt.grype_config([entry], TODAY)
    assert 'vulnerability: "GHSA-abcd-1234"' in config
    assert 'name: "openssl"' in config
    assert "ignore: []" in vt.grype_config([], TODAY)


def test_check_strict_fails_on_expired(tmp_path: Path) -> None:
    path = tmp_path / "t.toml"
    path.write_text(
        "schema_version = 1\n[[finding]]\n"
        'id = "CVE-2026-1"\nstatement = "Not reachable from any Hangar code path."\n'
        'owner = "@a"\nrecorded = 2026-09-01\nexpires = 2026-11-01\n'
    )
    assert vt.main(["check", "--file", str(path), "--today", "2026-12-15"]) == 0
    assert vt.main(["check", "--file", str(path), "--today", "2026-12-15", "--strict"]) == 1


def test_grype_config_refuses_invalid_file(tmp_path: Path) -> None:
    path = tmp_path / "t.toml"
    path.write_text('schema_version = 1\n[[finding]]\nid = "CVE-2026-1"\n')
    assert vt.main(["grype-config", "--file", str(path)]) == 1
