"""Valid, minimal content for every PR-tier remediation (spec 009, issue #203).

Adapters choose the PATH (a platform concern: ``.github/`` vs ``.gitea/``, Dependabot vs
Renovate); this module renders what goes IN it, by check and file format, so both adapters
write the same content. Every file parses as its format and its adapter's own detector passes
it for the right reason (a real cooldown block, not a word that happens to match).

It never replaces a file that exists, except the update-bot config, which the ``cooldown``
fix edits in place: a cooldown is inserted into each Dependabot update entry (a text edit, so
comments and layout survive) or merged into Renovate JSON. When the existing file cannot be
edited safely the fix is refused with :class:`ContentUnsafe` — no PR, an honest error.
"""

from __future__ import annotations

import difflib
import json
import re

from hangar.providers.base import ContentUnsafe

DEFAULT_COOLDOWN_DAYS = 7

_MIT = """MIT License

Copyright (c) {year} {owner}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

_SECURITY = """# Security policy

## Reporting a vulnerability

Please do not report security vulnerabilities in public issues, pull requests or
discussions.

Report them privately to the maintainers of {repo}, using the hosting platform's private
vulnerability reporting where it is enabled, or by contacting the repository owner
({owner}) directly. Include a description of the issue, the steps to reproduce it and the
versions affected.

You should receive an acknowledgement within a few working days. Please give the
maintainers reasonable time to release a fix before disclosing the issue publicly.

## Supported versions

Security fixes are made to the latest release.
"""

_CONTRIBUTING = """# Contributing to {repo}

Thank you for your interest in contributing.

## Reporting problems

Open an issue describing what happened, what you expected and how to reproduce it.
Report security vulnerabilities privately instead; see SECURITY.md if present.

## Proposing changes

1. Fork the repository and create a branch from the default branch.
2. Keep each change focused, and add or update tests where they apply.
3. Open a pull request that explains what the change does and why.

A maintainer will review the pull request. Changes are merged once review comments are
resolved and checks pass.
"""

_CODEOWNERS = """# Code owners (proposed by Hangar). Every path below is owned by the repository owner;
# replace or refine these entries with the right people or teams before merging.
* @{owner}
"""

_BUG_REPORT = """---
name: Bug report
about: Report a problem so it can be fixed
title: ""
labels: bug
assignees: ""
---

## What happened

A clear description of the problem.

## Steps to reproduce

1.
2.

## Expected behaviour

What you expected to happen instead.

## Environment

Version, operating system and anything else relevant.
"""

_DEPENDABOT = """# Dependabot version updates (proposed by Hangar). Add an entry for each package
# ecosystem this repository uses; see the Dependabot configuration reference.
version: 2
updates:
  - package-ecosystem: "github-actions"
    directory: "/"
    schedule:
      interval: "weekly"
    cooldown:
      default-days: {days}
"""

_RELEASE_PLEASE = {
    "$schema": "https://raw.githubusercontent.com/googleapis/release-please/main/schemas/config.json",
    "packages": {".": {"release-type": "simple"}},
}

_RENOVATE_SCHEMA = "https://docs.renovatebot.com/renovate-schema.json"

# Files a cooldown edit may touch, by format. JSON5 and .renovaterc variants are not edited.
_YAML_SUFFIXES = (".yml", ".yaml")


def _json(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _days(target: int | None) -> int:
    return target if target is not None and target > 0 else DEFAULT_COOLDOWN_DAYS


def proposed_content(
    check_id: str,
    path: str,
    *,
    owner: str,
    repo: str,
    year: int,
    target: int | None = None,
    existing: str | None = None,
) -> str:
    """The exact content Hangar proposes for ``path`` to remediate ``check_id``.

    ``existing`` is the file's current content on the base branch (None when absent).
    Raises :class:`ContentUnsafe` when the file exists and must not be replaced, or cannot be
    edited safely, and ``ValueError`` for a check with no content correction.
    """
    days = _days(target)
    if check_id == "cooldown" and existing is not None:
        return add_cooldown(path, existing, days)
    if existing is not None:
        raise ContentUnsafe(
            f"{path} already exists on the default branch; Hangar does not replace an existing "
            "file. Review it by hand."
        )
    name = path.rsplit("/", 1)[-1]
    if check_id == "license":
        return _MIT.format(year=year, owner=owner)
    if check_id == "security_md":
        return _SECURITY.format(repo=repo, owner=owner)
    if check_id == "contributing":
        return _CONTRIBUTING.format(repo=repo)
    if check_id == "codeowners":
        return _CODEOWNERS.format(owner=owner)
    if check_id == "templates":
        return _BUG_REPORT
    if check_id in ("dependabot_updates", "cooldown"):
        if name.endswith(_YAML_SUFFIXES):
            return _DEPENDABOT.format(days=days)
        if name == "renovate.json":
            return _json(
                {
                    "$schema": _RENOVATE_SCHEMA,
                    "extends": ["config:recommended"],
                    "minimumReleaseAge": f"{days} days",
                }
            )
    if check_id == "release_please":
        return _json(_RELEASE_PLEASE)
    raise ValueError(f"no content correction for check '{check_id}' at '{path}'")


_ECOSYSTEM = re.compile(r"^(?P<dash>[ ]*)-[ ]+(?P<key>package-ecosystem\s*:)")


def add_cooldown(path: str, text: str, days: int) -> str:
    """Add a cooldown of ``days`` to an existing update-bot config, keeping everything else."""
    name = path.rsplit("/", 1)[-1]
    if name.endswith(_YAML_SUFFIXES):
        return _dependabot_with_cooldown(path, text, days)
    if name.endswith(".json") and not name.endswith(".json5"):
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ContentUnsafe(f"{path} is not valid JSON, so Hangar will not edit it.") from exc
        if not isinstance(data, dict):
            raise ContentUnsafe(f"{path} is not a JSON object, so Hangar will not edit it.")
        if "minimumReleaseAge" in data or "stabilityDays" in data:
            raise ContentUnsafe(f"{path} already declares a minimum release age.")
        data["minimumReleaseAge"] = f"{days} days"
        return _json(data)
    raise ContentUnsafe(f"Hangar does not edit {path}; add a cooldown to it by hand.")


def _dependabot_with_cooldown(path: str, text: str, days: int) -> str:
    if "\t" in text:
        raise ContentUnsafe(f"{path} is indented with tabs, so Hangar will not edit it.")
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if _ECOSYSTEM.match(line)]
    if not starts or not any(re.match(r"^updates\s*:", line) for line in lines):
        raise ContentUnsafe(
            f"{path} has no recognisable update entries, so Hangar will not edit it."
        )
    out = list(lines)
    # Walk the entries bottom-up so earlier insertion points stay valid.
    for start in reversed(starts):
        m = _ECOSYSTEM.match(lines[start])
        if m is None:  # pragma: no cover - starts only holds matching lines
            continue
        dash = len(m.group("dash"))
        key_col = m.start("key")
        end = start + 1
        last = start
        while end < len(lines):
            line = lines[end]
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                indent = len(line) - len(line.lstrip(" "))
                if indent <= dash:
                    break
                last = end
            end += 1
        block = lines[start : last + 1]
        if any(re.match(rf"^[ ]{{{key_col}}}cooldown\s*:", b) for b in block):
            continue
        pad = " " * key_col
        out[last + 1 : last + 1] = [f"{pad}cooldown:", f"{pad}  default-days: {days}"]
    result = "\n".join(out) + "\n"
    if result == text or result == text + "\n":
        raise ContentUnsafe(f"{path} already declares a cooldown on every update entry.")
    return result


def unified_diff(path: str, before: str | None, after: str) -> str:
    """A unified diff from the current content (or an absent file) to the proposed one."""
    return "".join(
        difflib.unified_diff(
            (before or "").splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile="/dev/null" if before is None else f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def side_effects(check_id: str, path: str, *, existing: bool) -> list[str]:
    """What merging the proposed file does beyond the check, for the operator to review."""
    effects: list[str] = []
    if check_id == "license":
        effects.append(
            "Licenses the repository under the MIT License with the connection owner as the "
            "copyright holder. Choosing a license is a legal decision: change the license or "
            "the holder in the pull request if MIT is not right."
        )
    if check_id == "codeowners":
        effects.append(
            "Requests reviews from the repository owner on every change. For an organisation, "
            "replace the owner with a team before merging, or reviews cannot be assigned."
        )
    if check_id in ("dependabot_updates", "cooldown") and not existing:
        if path.endswith(_YAML_SUFFIXES):
            effects.append(
                "Turns on Dependabot version updates for GitHub Actions; Dependabot will open "
                "pull requests weekly. Add entries for other ecosystems as needed."
            )
        else:
            effects.append(
                "Turns on Renovate with its recommended preset, if the Renovate app runs on "
                "this server; Renovate will open dependency update pull requests."
            )
    if check_id == "cooldown" and existing:
        effects.append(
            "Delays every dependency update in this config until a release is old enough; "
            "nothing else in the file changes."
        )
    if check_id == "release_please":
        effects.append(
            "Adds a release-please configuration only. Releases are produced only once a "
            "release-please workflow (or app) runs; the release type is 'simple'."
        )
    return effects


def pr_title(check_label: str) -> str:
    return f"{check_label} (via Hangar)"


def pr_body(check_label: str, path: str, effects: list[str]) -> str:
    lines = [
        f"Hangar proposes this change to remediate the failing check **{check_label}**.",
        "",
        f"It changes one file, `{path}`, on a review branch. Hangar never pushes to the default "
        "branch and never merges: review the change, edit it on this branch if needed, and "
        "merge it yourself.",
        "",
        "After the merge, Hangar counts the check as fixed only when a fresh read of the "
        "repository shows it passing.",
    ]
    if effects:
        lines += ["", "**Review before merging:**", ""] + [f"- {e}" for e in effects]
    return "\n".join(lines) + "\n"


# Settings a settings-tier fix turns on, in order, with the disclosure shown before consent.
SETTINGS: dict[str, list[tuple[str, str]]] = {
    "dependabot_alerts": [("dependabot_alerts", "Dependabot alerts")],
    "dependabot_security_updates": [
        ("dependabot_alerts", "Dependabot alerts"),
        ("dependabot_security_updates", "Dependabot security updates"),
    ],
    "private_vulnerability_reporting": [
        ("private_vulnerability_reporting", "Private vulnerability reporting")
    ],
}


def settings_side_effects(check_id: str) -> list[str]:
    if check_id == "dependabot_alerts":
        return [
            "Turns on Dependabot alerts (and, if off, the dependency graph). Vulnerable "
            "dependencies are then reported in the repository's security view.",
        ]
    if check_id == "dependabot_security_updates":
        return [
            "Security updates require Dependabot alerts (and the dependency graph), so Hangar "
            "enables alerts first if they are off. Alerts stay on afterwards.",
            "Dependabot will open pull requests that update vulnerable dependencies.",
        ]
    if check_id == "private_vulnerability_reporting":
        return [
            "Turns on private vulnerability reporting. Anyone can then report a vulnerability "
            "privately; each report opens a draft security advisory that the repository's "
            "maintainers are notified of and must triage.",
        ]
    return []
