"""Spec 015 — the published Markdown's links and anchors resolve (``scripts/check_links.py``).

The committed tree must pass offline (no network in CI), and each rule the checker applies is
pinned against a small temporary tree so a broken link cannot hide behind a lenient parser.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _ROOT / "scripts" / "check_links.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_links", _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_links"] = mod
    spec.loader.exec_module(mod)
    return mod


cl = _load()


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return tmp_path


def _reasons(root: Path) -> list[tuple[str, str]]:
    return [(f.target, f.reason) for f in cl.check(root)]


def test_the_committed_docs_have_no_broken_relative_link_or_anchor() -> None:
    findings = cl.check(_ROOT)
    assert findings == [], "\n".join(str(f) for f in findings)
    assert cl.main(["check"]) == 0


def test_the_operator_docs_are_in_scope() -> None:
    scanned = {p.relative_to(_ROOT).as_posix() for p in cl.markdown_files(_ROOT)}
    for doc in (
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "docs/operator-guide.md",
        "docs/configuration.md",
        "docs/known-limitations.md",
        "docs/release/repository-controls.md",
    ):
        assert doc in scanned, doc
    assert not any(p.startswith("specs/") for p in scanned)


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"README.md": "See [guide](docs/guide.md).\n"})
    assert _reasons(root) == [("docs/guide.md", "file does not exist")]
    assert cl.main(["--root", str(root)]) == 1


def test_a_missing_anchor_is_reported_and_a_present_one_is_not(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "README.md": "[ok](docs/g.md#install-a-pinned-image) [bad](docs/g.md#nope)\n",
            "docs/g.md": "# Guide\n\n## Install a pinned image\n",
        },
    )
    assert _reasons(root) == [("docs/g.md#nope", "no heading or anchor '#nope'")]


def test_same_file_anchor(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"a.md": "## Here\n\n[up](#here) [gone](#there)\n"})
    assert _reasons(root) == [("#there", "no heading or anchor '#there'")]


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("Choosing an access mode", "choosing-an-access-mode"),
        ("Configuration (environment / secrets)", "configuration-environment--secrets"),
        ("Repo-level overrides — `.hangar.json`", "repo-level-overrides--hangarjson"),
        ("Tests & CI", "tests--ci"),
        ("Gitea: **experimental**", "gitea-experimental"),
        ("[Linked](x.md) heading", "linked-heading"),
        ("snake_case stays", "snake_case-stays"),
    ],
)
def test_github_anchor_rule(heading: str, slug: str) -> None:
    assert cl.slugify(heading) == slug


def test_duplicate_headings_get_numbered_suffixes() -> None:
    assert {"notes", "notes-1", "notes-2"} <= cl.slugs("## Notes\n## Notes\n### Notes\n")


def test_html_anchors_count() -> None:
    assert "fresh-host" in cl.slugs('<a id="fresh-host"></a>\n')


def test_links_and_headings_inside_fences_and_code_spans_are_ignored(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "a.md": "```md\n[x](missing.md)\n## Fake\n```\n`[y](also-missing.md)`\n[z](#fake)\n",
        },
    )
    assert _reasons(root) == [("#fake", "no heading or anchor '#fake'")]


def test_directories_images_and_reference_definitions_resolve(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "README.md": "[ops](docs/ops/) ![s](docs/img.png)\n\n[ref]: docs/missing.md\n",
            "docs/ops/x.md": "# x\n",
            "docs/img.png": "png",
        },
    )
    assert _reasons(root) == [("docs/missing.md", "file does not exist")]


def test_external_and_mail_links_are_not_fetched_offline(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"a.md": "[gh](https://example.invalid/x) [m](mailto:a@b.c)\n"})
    assert cl.check(root) == []


def test_a_link_outside_the_repository_is_reported(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"repo/a.md": "[up](../../etc/passwd)\n"})
    assert _reasons(root / "repo") == [("../../etc/passwd", "points outside the repository")]


def test_a_pending_link_is_accepted_only_while_its_target_is_absent(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "README.md": "[c](docs/connecting.md#permissions)\n",
            "scripts/links_pending.txt": "# comment\ndocs/connecting.md  # spec 013\n",
        },
    )
    assert cl.check(root) == []
    assert cl.load_pending(root) == {"docs/connecting.md": "spec 013"}
    # Once the sibling spec lands the document, the link (and its anchor) is checked normally.
    (root / "docs").mkdir()
    (root / "docs" / "connecting.md").write_text("# Connecting\n", encoding="utf-8")
    assert _reasons(root) == [
        ("docs/connecting.md#permissions", "no heading or anchor '#permissions'")
    ]
    assert cl.stale_pending(root) == ["docs/connecting.md"]


def test_every_pending_entry_names_its_owner() -> None:
    # The list may be empty once every sibling document has landed; each entry it does
    # hold must still name the spec that owes the document.
    assert (_ROOT / "scripts" / "links_pending.txt").is_file(), "the pending list is declared"
    pending = cl.load_pending(_ROOT)
    assert all(owner != "unspecified" for owner in pending.values()), pending


@pytest.mark.parametrize(
    ("status", "verdict"),
    [
        (200, "ok"),
        (301, "ok"),
        (404, "broken"),
        (410, "broken"),
        (403, "unavailable"),
        (401, "unavailable"),
        (429, "unavailable"),
        ("URLError", "unavailable"),
    ],
)
def test_external_classification(status: int | str, verdict: str) -> None:
    assert cl.classify(status) == verdict


def test_the_checker_never_reads_credentials() -> None:
    source = _SCRIPT.read_text(encoding="utf-8")
    assert "os.environ" not in source and "getenv" not in source
    assert '"Authorization"' not in source and "'Authorization'" not in source
    assert "add_header" not in source and "GITHUB_TOKEN" not in source


# --- issue forms (spec 015 US3) ---------------------------------------------------------------

_FORMS = _ROOT / ".github" / "ISSUE_TEMPLATE"


def _form(name: str) -> dict:
    import yaml

    return yaml.safe_load((_FORMS / name).read_text(encoding="utf-8"))


def test_every_issue_form_linked_from_the_docs_exists() -> None:
    import re

    linked: set[str] = set()
    for md in cl.markdown_files(_ROOT):
        linked |= set(re.findall(r"issues/new\?template=([\w.-]+)", md.read_text("utf-8")))
    assert {"bug_report.yml", "security_contact.yml"} <= linked
    missing = sorted(t for t in linked if not (_FORMS / t).is_file())
    assert not missing, f"docs link issue forms that do not exist: {missing}"


def test_issue_forms_are_well_formed() -> None:
    for path in sorted(_FORMS.glob("*.yml")):
        if path.name == "config.yml":
            continue
        form = _form(path.name)
        assert form["name"] and form["description"] and form["body"], path.name
        ids = [item["id"] for item in form["body"] if "id" in item]
        assert len(ids) == len(set(ids)), f"duplicate ids in {path.name}"


def test_the_bug_form_asks_for_what_triage_needs_and_for_redaction() -> None:
    form = _form("bug_report.yml")
    required = {
        item["id"]
        for item in form["body"]
        if item.get("validations", {}).get("required")
        or any(
            o.get("required")
            for o in item.get("attributes", {}).get("options", [])
            if isinstance(o, dict)
        )
    }
    assert {"what-happened", "version", "access-mode", "provider", "deployment"} <= required
    assert "redacted" in required
    intro = form["body"][0]["attributes"]["value"]
    assert "SECURITY.md" in intro and "Redact" in intro


def test_the_security_contact_form_collects_no_details() -> None:
    form = _form("security_contact.yml")
    kinds = {item["type"] for item in form["body"]}
    # Only an explanation and a confirmation checkbox: no free-text field a reporter could
    # fill with the details of an undisclosed vulnerability.
    assert kinds == {"markdown", "checkboxes"}


def test_the_issue_chooser_links_only_channels_that_exist_in_the_repository() -> None:
    import yaml

    config = yaml.safe_load((_FORMS / "config.yml").read_text(encoding="utf-8"))
    assert config["blank_issues_enabled"] is False
    urls = [link["url"] for link in config["contact_links"]]
    # Discussions are disabled on the repository and private vulnerability reporting was not
    # enabled when spec 015 reviewed it; the chooser points at documents in this repository,
    # which the link check below keeps alive.
    prefix = "https://github.com/get2knowio/hangar/blob/main/"
    for url in urls:
        assert url.startswith(prefix), url
        assert (_ROOT / url.removeprefix(prefix)).is_file(), url
