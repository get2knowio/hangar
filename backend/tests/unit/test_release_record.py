"""Tests for ``scripts/release/release_record.py`` (spec 005, FR-016/FR-018)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "release" / "release_record.py"
DOC = REPO_ROOT / "docs" / "release" / "image-verification.md"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hangar_release_record", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rr = _load()
D = "sha256:" + "a" * 64
D_AMD = "sha256:" + "b" * 64
D_ARM = "sha256:" + "c" * 64
PREV = "sha256:" + "d" * 64
SHA = "1" * 40
GATES = {"checks": "success", "scan": "success", "smoke": "success", "decide": "success"}


def _plan(**over: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "version_tag": {"tag": "0.3.12", "digest": D, "action": "create", "current_digest": None},
        "aliases": [
            {
                "alias": "latest",
                "target_version": "0.3.12",
                "target_digest": D,
                "current_digest": PREV,
                "action": "move",
            }
        ],
    }
    plan.update(over)
    return plan


def _build(**over: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "image": "ghcr.io/get2knowio/hangar",
        "tag": "v0.3.12",
        "source_sha": SHA,
        "digest": D,
        "platform_digests": {"linux/arm64": D_ARM, "linux/amd64": D_AMD},
        "candidate_tag": "candidate-111111111111-9-1",
        "run_url": "https://github.com/get2knowio/hangar/actions/runs/9",
        "repo_slug": "get2knowio/hangar",
        "prerelease": False,
        "applied_plan": _plan(),
        "gates": GATES,
        "vulnerabilities": {"linux/amd64": {"critical": 0, "high": 0}},
        "now": dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.UTC),
    }
    kwargs.update(over)
    return rr.build_record(**kwargs)


def test_record_binds_identity_and_previous_known_good() -> None:
    rec = _build()
    assert rec["version"] == "0.3.12"
    assert rec["source_sha"] == SHA
    assert list(rec["platform_digests"]) == ["linux/amd64", "linux/arm64"]
    assert rec["aliases"][0]["previous_digest"] == PREV
    assert rec["generated_at"] == "2026-12-15T12:00:00Z"


def test_signature_command_pins_the_exact_workflow_identity() -> None:
    cmd = _build()["verify"]["signature"]
    assert f"ghcr.io/get2knowio/hangar@{D}" in cmd
    assert (
        "https://github.com/get2knowio/hangar/.github/workflows/release.yml@refs/tags/v0.3.12"
        in cmd
    )
    assert "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in cmd
    assert (
        "--signer-workflow get2knowio/hangar/.github/workflows/release.yml"
        in (_build()["verify"]["provenance"])
    )


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"digest": "sha256:short"}, "digest"),
        ({"source_sha": "abc"}, "source_sha"),
        ({"platform_digests": {}}, "platform_digests is empty"),
        ({"platform_digests": {"linux/amd64": "nope"}}, "platform digest"),
        ({"gates": {**GATES, "smoke": "failure"}}, "gates not green"),
        ({"tag": "v0.3.13"}, "applied plan"),
        ({"tag": "0.3.12"}, "must start with v"),
    ],
)
def test_invalid_inputs_refuse_a_record(over: dict[str, Any], needle: str) -> None:
    with pytest.raises(rr.RecordError, match=needle):
        _build(**over)


def test_markdown_has_every_section() -> None:
    md = rr.render_markdown(_build())
    for heading in (
        "## Identity",
        "## Platforms",
        "## Verify",
        "## Gates",
        "## Vulnerabilities",
        "## Aliases",
        "## Assurances not provided",
    ):
        assert heading in md
    assert PREV in md


def test_prerelease_record_states_no_alias_moved() -> None:
    plan = _plan(
        version_tag={"tag": "0.4.0-rc.1", "digest": D, "action": "create", "current_digest": None},
        aliases=[],
    )
    rec = _build(tag="v0.4.0-rc.1", prerelease=True, applied_plan=plan)
    md = rr.render_markdown(rec)
    assert "(prerelease)" in md and "No alias moved" in md


def test_summarize_grype_counts_fixable() -> None:
    report = {
        "matches": [
            {"vulnerability": {"severity": "High", "fix": {"state": "fixed"}}},
            {"vulnerability": {"severity": "Critical", "fix": {"state": "not-fixed"}}},
            {"vulnerability": {"severity": "Medium", "fix": {"state": "fixed"}}},
        ],
        "ignoredMatches": [{}],
    }
    counts = rr.summarize_grype(report)
    assert counts["high"] == 1 and counts["critical"] == 1 and counts["medium"] == 1
    assert counts["fixable_high_or_critical"] == 1
    assert counts["ignored"] == 1


def test_cli_build_writes_both_files(tmp_path: Path) -> None:
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(_plan()))
    code = rr.main(
        [
            "build",
            "--image=ghcr.io/get2knowio/hangar",
            "--tag=v0.3.12",
            f"--sha={SHA}",
            f"--digest={D}",
            f"--platform-digests={json.dumps({'linux/amd64': D_AMD})}",
            "--candidate-tag=candidate-x",
            "--run-url=https://example.invalid/run",
            "--repo-slug=get2knowio/hangar",
            f"--plan={plan}",
            f"--gates={json.dumps(GATES)}",
            f"--out-dir={tmp_path / 'out'}",
        ]
    )
    assert code == 0
    assert json.loads((tmp_path / "out" / "release-record.json").read_text())["digest"] == D
    assert (tmp_path / "out" / "release-record.md").read_text().startswith("# Hangar v0.3.12")


def test_verification_doc_lists_every_unprovided_assurance() -> None:
    """FR-018: the doc and the record withhold the same claims."""
    text = DOC.read_text()
    for assurance, _ in rr.ASSURANCES_NOT_PROVIDED:
        assert assurance in text, assurance
