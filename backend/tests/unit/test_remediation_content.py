"""Issue #203 / spec 009: every remediation file is valid, minimal content for its format.

Each file Hangar proposes is parsed as its own format (YAML, JSON, Markdown front matter,
CODEOWNERS), sits at a path its adapter's detector reads, and passes that detector for the
right reason. The cooldown edit keeps every existing line and refuses what it cannot edit
safely rather than replacing the file.
"""

from __future__ import annotations

import difflib
import json
import re

import pytest
import yaml

from hangar.providers import remediation_content as rc
from hangar.providers.base import ContentUnsafe
from hangar.providers.gitea import adapter as gitea_adapter
from hangar.providers.gitea import detection as gitea_detection
from hangar.providers.github import adapter as github_adapter
from hangar.providers.github import detection as github_detection

_KW = {"owner": "acme", "repo": "api", "year": 2026}

ADAPTERS = {
    "github": (github_adapter._PR_FILES, github_detection),
    "gitea": (gitea_adapter._PR_FILES, gitea_detection),
}
CASES = [
    (name, check, path) for name, (files, _) in ADAPTERS.items() for check, path in files.items()
]


class _FakeFiles:
    """The ``read_text`` slice of a detector's file reader, over a dict of files."""

    def __init__(self, files: dict[str, str]) -> None:
        self._files = files

    async def read_text(self, path: str) -> str | None:
        return self._files.get(path)


def _front_matter(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "an issue form template must open with YAML front matter"
    data = yaml.safe_load(m.group(1))
    assert isinstance(data, dict)
    return data


def _assert_valid(check: str, path: str, text: str, days: int = rc.DEFAULT_COOLDOWN_DAYS) -> None:
    """Parse ``text`` as the format ``path`` names and check the content means what it says."""
    assert text.endswith("\n") and text.strip(), path
    name = path.rsplit("/", 1)[-1]
    if name.endswith((".yml", ".yaml")):
        data = yaml.safe_load(text)
        assert data["version"] == 2
        assert data["updates"], "a Dependabot config needs at least one update entry"
        for entry in data["updates"]:
            assert entry["package-ecosystem"] and entry["directory"]
            assert entry["schedule"]["interval"] in ("daily", "weekly", "monthly")
            assert entry["cooldown"]["default-days"] == days
    elif name.endswith(".json"):
        data = json.loads(text)
        assert isinstance(data, dict)
        if name == "renovate.json":
            assert data["extends"] == ["config:recommended"]
            assert data["minimumReleaseAge"] == f"{days} days"
        if name == "release-please-config.json":
            assert data["packages"]["."]["release-type"]
    elif name == "CODEOWNERS":
        rules = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
        assert rules
        for rule in rules:
            pattern, *owners = rule.split()
            assert pattern and owners and all(o.startswith("@") for o in owners), rule
    elif name == "bug_report.md":
        meta = _front_matter(text)
        assert meta["name"] and meta["about"]
    elif name == "LICENSE":
        assert text.startswith("MIT License\n")
        assert "Copyright (c) 2026 acme" in text
    else:
        assert name.endswith(".md")
        assert text.startswith("# "), "a Markdown document opens with a heading"


@pytest.mark.parametrize(("provider", "check", "path"), CASES)
def test_every_proposed_file_parses_as_its_format(provider: str, check: str, path: str) -> None:
    _assert_valid(check, path, rc.proposed_content(check, path, **_KW))


@pytest.mark.parametrize(("provider", "check", "path"), CASES)
def test_every_proposed_path_is_one_the_detector_reads(
    provider: str, check: str, path: str
) -> None:
    """A PR at a path the detector never reads would merge and still fail the check."""
    detection = ADAPTERS[provider][1]
    if check == "license" and provider == "github":
        return  # GitHub's license check reads the repository's detected license, not a path
    if check == "cooldown":
        candidates = detection._DEPENDABOT_CONFIG_FILES + detection._RENOVATE_CONFIG_FILES
    else:
        candidates = detection._FILE_CHECKS[check]
    assert any(path == c or path.startswith(c + "/") for c in candidates), (path, candidates)


@pytest.mark.parametrize("provider", sorted(ADAPTERS))
async def test_the_cooldown_file_passes_the_detector(provider: str) -> None:
    files, detection = ADAPTERS[provider]
    path = files["cooldown"]
    text = rc.proposed_content("cooldown", path, **_KW)
    assert await detection._has_cooldown(_FakeFiles({path: text})) is True


def test_the_policy_target_sets_the_cooldown_days() -> None:
    text = rc.proposed_content("cooldown", ".github/dependabot.yml", target=14, **_KW)
    _assert_valid("cooldown", ".github/dependabot.yml", text, days=14)
    text = rc.proposed_content("cooldown", "renovate.json", target=3, **_KW)
    _assert_valid("cooldown", "renovate.json", text, days=3)


def test_the_dependabot_template_mentions_cooldown_only_in_the_block() -> None:
    """The detector is a substring check; the file must not pass it through a comment."""
    text = rc.proposed_content("dependabot_updates", ".github/dependabot.yml", **_KW)
    without_block = re.sub(r"(?m)^\s*cooldown:\n\s*default-days: \d+\n", "", text)
    assert "cooldown" not in without_block


@pytest.mark.parametrize(("provider", "check", "path"), CASES)
def test_an_existing_file_is_never_replaced(provider: str, check: str, path: str) -> None:
    if check == "cooldown":
        return  # the one in-place edit; covered below
    with pytest.raises(ContentUnsafe, match="does not replace"):
        rc.proposed_content(check, path, existing="something the owner wrote\n", **_KW)


_EXISTING_DEPENDABOT = """\
# our bots
version: 2
updates:
  - package-ecosystem: "npm"   # the app
    directory: "/"
    schedule:
      interval: "daily"
    labels: ["deps"]

  # actions are pinned by sha
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: weekly
    cooldown:
      default-days: 3
  - package-ecosystem: pip
    directory: "/backend"
    schedule: {interval: monthly}
"""


def test_cooldown_edit_keeps_every_line_and_adds_only_missing_blocks() -> None:
    after = rc.add_cooldown(".github/dependabot.yml", _EXISTING_DEPENDABOT, 7)
    before_lines = _EXISTING_DEPENDABOT.splitlines()
    after_lines = after.splitlines()
    # Every original line survives, in order (comments and layout included).
    it = iter(after_lines)
    assert all(line in it for line in before_lines)
    diff = difflib.ndiff(before_lines, after_lines)
    added = [ln[2:].strip() for ln in diff if ln.startswith("+ ")]
    assert not [ln for ln in difflib.ndiff(before_lines, after_lines) if ln.startswith("- ")]
    assert added == ["cooldown:", "default-days: 7", "cooldown:", "default-days: 7"]
    data = yaml.safe_load(after)
    assert [u["cooldown"]["default-days"] for u in data["updates"]] == [7, 3, 7]
    assert data["updates"][0]["labels"] == ["deps"]


def test_cooldown_edit_of_renovate_json_merges_the_key() -> None:
    existing = json.dumps({"extends": ["config:base"], "labels": ["deps"]})
    after = json.loads(rc.add_cooldown("renovate.json", existing, 5))
    assert after == {"extends": ["config:base"], "labels": ["deps"], "minimumReleaseAge": "5 days"}


@pytest.mark.parametrize(
    ("path", "text", "reason"),
    [
        (".github/dependabot.yml", "version: 2\nupdates:\n\t- package-ecosystem: npm\n", "tabs"),
        (".github/dependabot.yml", "version: 2\n", "no recognisable update entries"),
        (
            ".github/dependabot.yml",
            "version: 2\nupdates:\n  - package-ecosystem: npm\n    cooldown:\n      default-days: 1\n",
            "already declares a cooldown",
        ),
        ("renovate.json", "{not json", "not valid JSON"),
        ("renovate.json", "[]", "not a JSON object"),
        ("renovate.json", '{"minimumReleaseAge": "1 day"}', "already declares"),
        ("renovate.json5", "{}", "does not edit"),
        (".renovaterc", "{}", "does not edit"),
    ],
)
def test_cooldown_edit_refuses_what_it_cannot_edit_safely(path, text, reason) -> None:
    with pytest.raises(ContentUnsafe, match=reason):
        rc.add_cooldown(path, text, 7)


def test_the_diff_is_against_the_current_content() -> None:
    new = rc.proposed_content("license", "LICENSE", **_KW)
    diff = rc.unified_diff("LICENSE", None, new)
    assert diff.startswith("--- /dev/null\n+++ b/LICENSE\n")
    edited = rc.add_cooldown(".github/dependabot.yml", _EXISTING_DEPENDABOT, 7)
    diff = rc.unified_diff(".github/dependabot.yml", _EXISTING_DEPENDABOT, edited)
    assert diff.count("\n+    cooldown:") == 2 and "\n-" not in diff.split("\n", 2)[2]


def test_side_effects_disclose_license_owners_and_security_alerts() -> None:
    assert "legal decision" in " ".join(rc.side_effects("license", "LICENSE", existing=False))
    assert "team" in " ".join(rc.side_effects("codeowners", ".github/CODEOWNERS", existing=False))
    effects = " ".join(rc.settings_side_effects("dependabot_security_updates"))
    assert "enables alerts first" in effects
    assert [n for n, _ in rc.SETTINGS["dependabot_security_updates"]] == [
        "dependabot_alerts",
        "dependabot_security_updates",
    ]
