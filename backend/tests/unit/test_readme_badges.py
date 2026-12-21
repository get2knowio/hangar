"""The ``readme_badges`` rule (catalog v2, issue #263): block, order and cross-checks.

A definite violation fails; whatever Hangar could not settle is ``unknown`` with the reason
(never a guessed pass — Constitution VIII); only a block every rule could be checked against
passes. The adapter glue (``detect``) is exercised with a fake file reader shaped like both
adapters' ``_Files``.
"""

from __future__ import annotations

import pytest

from hangar.domain.models import UnknownReason
from hangar.providers import readme_badges as rb
from hangar.providers.tree import TreeEntry, TreeIndex

GH = "https://github.com/acme/app"
RELEASE = (
    f"[![Latest release](https://img.shields.io/github/v/release/acme/app)]({GH}/releases/latest)"
)
CI = f"[![CI]({GH}/actions/workflows/ci.yml/badge.svg?branch=main)]({GH}/actions/workflows/ci.yml)"
CODEQL = (
    f"[![CodeQL]({GH}/actions/workflows/codeql.yml/badge.svg)]({GH}/actions/workflows/codeql.yml)"
)
COVERAGE = "[![Coverage](https://codecov.io/gh/acme/app/branch/main/graph/badge.svg)](https://codecov.io/gh/acme/app)"
SECURITY = "[![Security policy](https://img.shields.io/badge/security-policy-blue)](SECURITY.md)"
LICENSE = "[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)"
MSRV = "[![MSRV](https://img.shields.io/badge/MSRV-1.75-orange)](Cargo.toml)"

FACTS = rb.BadgeFacts(
    workflow_files=frozenset({"ci.yml", "codeql.yml"}),
    code_scanning="pass",
    security_md="pass",
    license="pass",
    license_spdx="MIT",
    rust=False,
)


def _readme(*badges: str, title: str = "# app\n\n", after: str = "\nSome text.\n") -> str:
    return title + "<!-- Badges -->\n" + "\n".join(badges) + "\n<!-- /Badges -->\n" + after


def _facts(**kw) -> rb.BadgeFacts:
    base = {
        "workflow_files": FACTS.workflow_files,
        "code_scanning": FACTS.code_scanning,
        "security_md": FACTS.security_md,
        "license": FACTS.license,
        "license_spdx": FACTS.license_spdx,
        "rust": FACTS.rust,
    }
    base.update(kw)
    return rb.BadgeFacts(**base)


def test_a_complete_block_in_order_passes() -> None:
    r = rb.evaluate(_readme(RELEASE, CI, CODEQL, SECURITY, LICENSE), FACTS)
    assert r.outcome == "pass", r.detail
    assert r.detail == "Badge block in order: Latest release, CI, CodeQL, Security policy, License"


def test_hangars_own_readme_passes_against_its_own_findings() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[3] / "README.md").read_text(encoding="utf-8")
    facts = _facts(license_spdx="AGPL-3.0")
    r = rb.evaluate(text, facts)
    assert r.outcome == "pass", r.detail


@pytest.mark.parametrize(
    ("readme", "problem"),
    [
        ("# app\n\nNo badges here.\n", "no <!-- Badges --> block"),
        ("<!-- Badges -->\n" + RELEASE + "\n<!-- /Badges -->\n# app\n", "not under the title"),
        ("# app\n\n## Usage\n\n<!-- Badges -->\n" + RELEASE + "\n", "follows a section"),
    ],
)
def test_the_block_must_exist_under_the_title(readme: str, problem: str) -> None:
    r = rb.evaluate(readme, FACTS)
    assert r.outcome == "fail" and problem in r.detail


def test_a_setext_title_counts_and_the_block_may_be_unterminated() -> None:
    text = "app\n===\n\n<!-- Badges -->\n" + "\n".join([RELEASE, CI, CODEQL, SECURITY, LICENSE])
    text += "\n\nprose that is not a badge ![x](https://example.com/x.png)\n"
    assert rb.evaluate(text, FACTS).outcome == "pass"


def test_out_of_order_badges_fail() -> None:
    r = rb.evaluate(_readme(CI, RELEASE, CODEQL, SECURITY, LICENSE), FACTS)
    assert r.outcome == "fail" and "Latest release badge comes after CI" in r.detail


def test_stack_specific_badges_come_last() -> None:
    facts = _facts(rust=True)
    ok = rb.evaluate(_readme(RELEASE, CI, CODEQL, SECURITY, LICENSE, MSRV), facts)
    assert ok.outcome == "pass", ok.detail
    bad = rb.evaluate(_readme(RELEASE, CI, MSRV, CODEQL, SECURITY, LICENSE), facts)
    assert bad.outcome == "fail" and "CodeQL badge comes after MSRV" in bad.detail
    missing = rb.evaluate(_readme(RELEASE, CI, CODEQL, SECURITY, LICENSE), facts)
    assert missing.outcome == "fail" and "missing MSRV badge" in missing.detail


def test_missing_required_badges_fail() -> None:
    r = rb.evaluate(_readme(CI, CODEQL), FACTS)
    assert r.outcome == "fail"
    for kind in ("Latest release", "Security policy", "License"):
        assert f"missing {kind} badge" in r.detail


def test_ci_badge_must_reference_an_existing_workflow() -> None:
    gone = CI.replace("ci.yml", "build.yml")
    r = rb.evaluate(_readme(RELEASE, gone, CODEQL, SECURITY, LICENSE), FACTS)
    assert r.outcome == "fail" and "missing workflow 'build.yml'" in r.detail
    travis = "[![Build](https://travis-ci.org/acme/app.svg)](https://travis-ci.org/acme/app)"
    r = rb.evaluate(_readme(RELEASE, travis, CODEQL, SECURITY, LICENSE), FACTS)
    assert r.outcome == "fail" and "does not reference a workflow" in r.detail
    shields = "[![CI](https://img.shields.io/github/actions/workflow/status/acme/app/ci.yml)](x)"
    assert (
        rb.evaluate(_readme(RELEASE, shields, CODEQL, SECURITY, LICENSE), FACTS).outcome == "pass"
    )


def test_unreadable_workflows_are_unknown_not_a_pass() -> None:
    r = rb.evaluate(_readme(RELEASE, CI, CODEQL, SECURITY, LICENSE), _facts(workflow_files=None))
    assert r.outcome == "unknown" and "workflows unreadable" in r.detail


def test_codeql_badge_follows_code_scanning() -> None:
    readme = _readme(RELEASE, CI, CODEQL, SECURITY, LICENSE)
    fail = rb.evaluate(readme, _facts(code_scanning="fail"))
    assert fail.outcome == "fail" and "code scanning is not enabled" in fail.detail
    unknown = rb.evaluate(readme, _facts(code_scanning="unknown"))
    assert unknown.outcome == "unknown"
    # No CodeQL badge is fine whatever code scanning says.
    assert (
        rb.evaluate(_readme(RELEASE, CI, SECURITY, LICENSE), _facts(code_scanning="fail")).outcome
        == "pass"
    )


def test_a_coverage_badge_is_never_judged() -> None:
    r = rb.evaluate(_readme(RELEASE, CI, CODEQL, COVERAGE, SECURITY, LICENSE), FACTS)
    assert r.outcome == "unknown" and "coverage floor" in r.detail
    # A definite violation still fails.
    bad = rb.evaluate(_readme(CI, RELEASE, COVERAGE), FACTS)
    assert bad.outcome == "fail"


def test_security_badge_follows_security_md() -> None:
    assert rb.evaluate(_readme(RELEASE, CI, LICENSE), _facts(security_md="fail")).outcome == "pass"
    r = rb.evaluate(_readme(RELEASE, CI, SECURITY, LICENSE), _facts(security_md="fail"))
    assert r.outcome == "fail" and "no SECURITY.md" in r.detail
    assert (
        rb.evaluate(_readme(RELEASE, CI, LICENSE), _facts(security_md="unknown")).outcome
        == "unknown"
    )


def test_license_badge_must_name_the_detected_license() -> None:
    readme = _readme(RELEASE, CI, CODEQL, SECURITY, LICENSE)
    r = rb.evaluate(readme, _facts(license_spdx="Apache-2.0"))
    assert r.outcome == "fail" and "detected license Apache-2.0" in r.detail
    # shields escapes "-" as "--": AGPL--3.0 names AGPL-3.0, and GPL-3.0 does not match it.
    agpl = "[![License](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)"
    assert (
        rb.evaluate(
            _readme(RELEASE, CI, CODEQL, SECURITY, agpl), _facts(license_spdx="AGPL-3.0")
        ).outcome
        == "pass"
    )
    assert (
        rb.evaluate(
            _readme(RELEASE, CI, CODEQL, SECURITY, agpl), _facts(license_spdx="GPL-3.0")
        ).outcome
        == "fail"
    )
    dynamic = "[![License](https://img.shields.io/github/license/acme/app)](LICENSE)"
    assert (
        rb.evaluate(
            _readme(RELEASE, CI, CODEQL, SECURITY, dynamic), _facts(license_spdx=None)
        ).outcome
        == "pass"
    )
    # No SPDX id to compare a static badge with: unknown, not a pass.
    assert rb.evaluate(readme, _facts(license_spdx=None)).outcome == "unknown"
    no_license = rb.evaluate(readme, _facts(license="fail"))
    assert no_license.outcome == "fail" and "no license was detected" in no_license.detail


def test_vanity_and_hard_coded_status_badges_fail() -> None:
    stars = "[![Stars](https://img.shields.io/github/stars/acme/app)](x)"
    made = "![Made with Python](https://img.shields.io/badge/made%20with-python-blue)"
    r = rb.evaluate(_readme(RELEASE, CI, CODEQL, SECURITY, LICENSE, stars, made), FACTS)
    assert r.outcome == "fail"
    assert "vanity badge 'Stars'" in r.detail and "vanity badge 'Made with Python'" in r.detail
    static_ci = "[![CI](https://img.shields.io/badge/build-passing-green)](x)"
    r = rb.evaluate(_readme(RELEASE, static_ci, CODEQL, SECURITY, LICENSE), FACTS)
    assert r.outcome == "fail" and "hard-coded CI image" in r.detail
    local = "![Coverage](docs/coverage.svg)"
    r = rb.evaluate(_readme(RELEASE, CI, CODEQL, local, SECURITY, LICENSE), FACTS)
    assert "hard-coded Coverage image" in r.detail


def test_html_and_reference_style_badges_are_parsed() -> None:
    html = (
        f'<a href="{GH}/releases/latest"><img src="https://img.shields.io/github/v/release/acme/app" alt="Latest release"></a>\n'
        f'<a href="{GH}/actions"><img alt="CI" src="{GH}/actions/workflows/ci.yml/badge.svg"></a>'
    )
    refs = "[![Security policy][sec-img]][sec]\n[![License][lic-img]][lic]"
    defs = (
        "\n[sec-img]: https://img.shields.io/badge/security-policy-blue\n[sec]: SECURITY.md\n"
        "[lic-img]: https://img.shields.io/badge/license-MIT-blue\n[lic]: LICENSE\n"
    )
    r = rb.evaluate(_readme(html, refs, after=defs), FACTS)
    assert r.outcome == "pass", r.detail
    assert [b.kind for b in rb.parse_badges(html + "\n" + refs, defs)] == [
        "release",
        "ci",
        "security",
        "license",
    ]


# --------------------------------------------------------------------- adapter glue
class _Files:
    def __init__(self, files: dict[str, str | None], *, forbidden: bool = False) -> None:
        self._files = files
        self._forbidden = forbidden
        self.index = TreeIndex(
            entries={p: TreeEntry("blob", "100644", "1" * 40) for p in files},
            workflows=[
                (p, TreeEntry("blob", "100644", "2" * 40))
                for p in files
                if p.startswith(".github/workflows/")
            ],
            tracked=None,
        )
        self.reads: list[str] = []

    async def exists(self, path: str) -> str:
        if self._forbidden:
            return "unknown"
        return "present" if path in self._files else "absent"

    async def read_text(self, path: str) -> str | None:
        self.reads.append(path)
        return self._files.get(path)

    async def _without_tree(self) -> str | None:
        return None


async def _detect(files: _Files, **kw):
    args = {
        "can_files": True,
        "fails": set(),
        "unknowns": set(),
        "evaluated": {"code_scanning", "security_md", "license"},
        "license_spdx": "MIT",
    }
    args.update(kw)
    return await rb.detect(files, **args)


async def test_detect_reads_the_readme_and_cross_checks_this_interrogation() -> None:
    files = _Files(
        {
            "README.md": _readme(RELEASE, CI, CODEQL, SECURITY, LICENSE),
            ".github/workflows/ci.yml": "on: push",
            ".github/workflows/codeql.yml": "on: push",
        }
    )
    assert await _detect(files) == (
        "pass",
        None,
        "Badge block in order: Latest release, CI, CodeQL, Security policy, License",
    )
    assert files.reads == ["README.md"]
    outcome, reason, detail = await _detect(files, fails={"code_scanning"})
    assert (outcome, reason) == ("fail", None) and "code scanning" in detail
    outcome, reason, _ = await _detect(files, unknowns={"code_scanning"})
    assert (outcome, reason) == ("unknown", UnknownReason.undeterminable)


async def test_detect_is_honest_about_what_it_cannot_read() -> None:
    assert await _detect(_Files({}), can_files=False) == (
        "unknown",
        UnknownReason.missing_permission,
        "",
    )
    assert await _detect(_Files({"README.md": "x"}, forbidden=True)) == (
        "unknown",
        UnknownReason.missing_permission,
        "",
    )
    outcome, _, detail = await _detect(_Files({}))
    assert outcome == "fail" and "no README" in detail
    outcome, reason, _ = await _detect(_Files({"README.md": None}))
    assert (outcome, reason) == ("unknown", UnknownReason.undeterminable)


async def test_a_rust_crate_needs_an_msrv_badge() -> None:
    files = _Files(
        {
            "README.md": _readme(RELEASE, CI, CODEQL, SECURITY, LICENSE),
            "Cargo.toml": "[package]",
            ".github/workflows/ci.yml": "",
            ".github/workflows/codeql.yml": "",
        }
    )
    outcome, _, detail = await _detect(files)
    assert outcome == "fail" and "missing MSRV badge" in detail


async def test_workflow_files_honesty() -> None:
    files = _Files({".github/workflows/ci.yml": ""})
    assert await rb.workflow_files(files) == frozenset({"ci.yml"})
    files.index.truncated = True
    assert await rb.workflow_files(files) is None
