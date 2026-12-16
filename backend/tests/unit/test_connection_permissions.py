"""Spec 013 FR-002/FR-005: the signal → permission table is complete, drives the App
manifest, and is exactly what ``docs/connecting.md`` tells the operator."""

from __future__ import annotations

import re
from pathlib import Path

from hangar.domain.checks import CATALOG
from hangar.domain.models import Capability, ProviderConnection
from hangar.providers.github.permissions import (
    SIGNALS,
    WRITE_GRANTS,
    manifest_permissions,
    write_capabilities_granted,
)
from hangar.providers.qualification import PATHS, path_for, unavailable_capabilities

DOC = Path(__file__).resolve().parents[3] / "docs" / "connecting.md"


def test_every_catalog_check_has_a_signal_row() -> None:
    covered = {c for s in SIGNALS for c in s.checks}
    assert covered == set(CATALOG), sorted(set(CATALOG) ^ covered)


def test_read_only_manifest_asks_for_no_write() -> None:
    perms = manifest_permissions(False)
    assert set(perms.values()) == {"read"}
    assert set(perms) == {s.app.split(":")[0] for s in SIGNALS}


def test_writable_manifest_raises_exactly_the_write_grants() -> None:
    read, write = manifest_permissions(False), manifest_permissions(True)
    raised = {k for k in write if write[k] != read.get(k)}
    named = {g.split(":")[0] for w in WRITE_GRANTS for g in w.app}
    assert raised == named
    assert all(write[k] == "write" for k in raised)


def test_write_capabilities_follow_the_installation() -> None:
    assert write_capabilities_granted(manifest_permissions(False)) == set()
    assert write_capabilities_granted(manifest_permissions(True)) == {
        Capability.open_pull_request,
        Capability.write_settings,
    }
    assert write_capabilities_granted(None) == set()


def _doc_rows(heading: str) -> list[list[str]]:
    text = DOC.read_text()
    section = text.split(heading, 1)[1]
    rows: list[list[str]] = []
    for line in section.splitlines()[1:]:
        if line.startswith("#"):
            break
        if line.startswith("|") and not re.match(r"^\|\s*-", line):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows[1:]  # drop the header row


def test_doc_signal_table_matches_code() -> None:
    rows = _doc_rows("### Permissions by signal")
    assert len(rows) == len(SIGNALS)
    for row, sig in zip(rows, SIGNALS, strict=True):
        signal, checks, app, fine, classic, gitea = row[0], row[2], row[3], row[4], row[5], row[6]
        assert signal == sig.signal
        assert set(re.findall(r"`([a-z_0-9]+)`", checks)) == set(sig.checks)
        expected_app = f"`{sig.app}`" + ("" if sig.confirmed else " (unconfirmed)")
        assert app == expected_app, (sig.signal, app)
        assert fine == sig.fine_grained and classic == sig.classic and gitea == sig.gitea


def test_doc_write_table_matches_code() -> None:
    rows = _doc_rows("### Extra grants for each write")
    assert len(rows) == len(WRITE_GRANTS)
    for row, w in zip(rows, WRITE_GRANTS, strict=True):
        assert row[0] == f"`{w.capability.value}`"
        assert row[2] == ", ".join(f"`{g}`" for g in w.app)
        assert row[3:6] == [w.fine_grained, w.classic, w.gitea]


def test_doc_qualification_table_matches_code() -> None:
    rows = _doc_rows("### Qualification by path")
    assert [r[0] for r in rows] == [f"`{p.id}`" for p in PATHS]
    for row, p in zip(rows, PATHS, strict=True):
        assert row[2] == ("yes" if p.live_verified else "**not verified against a live account**")


def _conn(**kw: object) -> ProviderConnection:
    base = dict(
        id="c", label="x", provider_type="github", scope="s", auth_mode="PAT", has_credential=True
    )
    base.update(kw)
    return ProviderConnection(**base)  # type: ignore[arg-type]


def test_path_for_each_advertised_path() -> None:
    assert path_for(_conn()).id == "github-pat"  # type: ignore[union-attr]
    assert path_for(_conn(app_id="1", installation_id=2, auth_mode="GitHub App")).id == (  # type: ignore[union-attr]
        "github-app"
    )
    assert path_for(_conn(app_id="1", installation_id=2, auth_mode="App")).id == (  # type: ignore[union-attr]
        "github-byo-app"
    )
    assert path_for(_conn(base_url="https://ghe.corp.example")).id == "github-ghes"  # type: ignore[union-attr]
    assert path_for(_conn(base_url="https://acme.ghe.com")).id == "github-ghec-dr"  # type: ignore[union-attr]
    assert path_for(_conn(provider_type="gitea", base_url="https://g.example")).id == (  # type: ignore[union-attr]
        "gitea-1.24"
    )
    assert path_for(_conn(is_demo=True)) is None


def test_unavailable_capabilities_name_the_grant_per_credential_type() -> None:
    gh_app = unavailable_capabilities(_conn(app_id="1", installation_id=2))
    assert {u["capability"] for u in gh_app} == {"open_pull_request", "write_settings"}
    assert all("GitHub App permission" in u["needs"] for u in gh_app)
    pat = unavailable_capabilities(_conn())
    assert all("fine-grained token" in u["needs"] for u in pat)
    gitea = unavailable_capabilities(_conn(provider_type="gitea"))
    assert {u["needs"] for u in gitea} == {w.gitea for w in WRITE_GRANTS}
    writable = unavailable_capabilities(
        _conn(granted_capabilities={Capability.open_pull_request, Capability.write_settings})
    )
    assert writable == []
