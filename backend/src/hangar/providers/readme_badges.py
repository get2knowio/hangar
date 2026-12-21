"""The ``readme_badges`` rule: a README badge block, cross-checked against Hangar's findings.

Shared by both adapters (catalog v2, issue #263). The rule:

- The README has a ``<!-- Badges -->`` block under the title (after the first level-1 heading,
  before the first level-2 heading). The block ends at ``<!-- /Badges -->`` or, without one,
  at the first blank line after its badges.
- Badges appear in this order: Latest release, CI, CodeQL, Coverage, Security policy, License,
  then anything stack-specific (e.g. MSRV for a Rust crate).
- Each badge agrees with what Hangar found for the repo:

  * **CI** must reference a workflow file that exists in the repo.
  * **CodeQL** only when the ``code_scanning`` check passes.
  * **Coverage** only where a coverage floor is gated. Hangar cannot observe that, so a
    coverage badge makes the result ``unknown`` (never a fabricated pass or fail).
  * **Security policy** when ``security_md`` passes, and never when it fails.
  * **License** when the ``license`` check passes, naming the detected license (a dynamic
    license badge reads the provider's own detection, so it agrees by construction).
  * **MSRV** on a Rust crate (``Cargo.toml`` at the root).

- No vanity badges (stars, downloads, forks, "made with", chat/social) and no hard-coded
  status images (a static badge or a committed image standing in for release, CI, CodeQL or
  coverage status).

A definite violation is a fail; otherwise anything Hangar could not settle is ``unknown``
with the reason, and only a block every rule could be checked against passes (Constitution
VIII). Pure functions over text the adapter already read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import unquote

from hangar.domain.models import UnknownReason

Tri = Literal["pass", "fail", "unknown"]
Outcome = Literal["pass", "fail", "unknown"]

# Canonical order; anything stack-specific (msrv, other) comes after all of these.
_ORDER = ["release", "ci", "codeql", "coverage", "security", "license"]
_LABELS = {
    "release": "Latest release",
    "ci": "CI",
    "codeql": "CodeQL",
    "coverage": "Coverage",
    "security": "Security policy",
    "license": "License",
    "msrv": "MSRV",
    "other": "stack-specific",
}
_STACK_RANK = len(_ORDER)
# Status badges a static image cannot honestly stand in for.
_STATUS_KINDS = frozenset({"release", "ci", "codeql", "coverage"})

_OPEN_RE = re.compile(r"<!--\s*badges\s*-->", re.IGNORECASE)
_CLOSE_RE = re.compile(r"<!--\s*/\s*badges\s*-->", re.IGNORECASE)
_H1_RE = re.compile(r"^(#\s+\S|<h1[\s>])", re.IGNORECASE)
_SETEXT_H1_RE = re.compile(r"^=+\s*$")
_H2_RE = re.compile(r"^(##\s+\S|<h2[\s>])", re.IGNORECASE)

# [![alt](img)](link) — optional titles in either pair.
_LINKED_MD = re.compile(
    r"\[!\[(?P<alt>[^\]]*)\]\((?P<img>[^)\s]+)(?:\s+\"[^\"]*\")?\)\]"
    r"\((?P<link>[^)\s]+)(?:\s+\"[^\"]*\")?\)"
)
# [![alt][ref]][linkref] — reference-style.
_LINKED_REF = re.compile(r"\[!\[(?P<alt>[^\]]*)\]\[(?P<img>[^\]]+)\]\]\[(?P<link>[^\]]+)\]")
# ![alt](img) — a bare image.
_BARE_MD = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<img>[^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HTML_A = re.compile(
    r"<a\s[^>]*?href=[\"'](?P<link>[^\"']+)[\"'][^>]*>(?P<body>.*?)</a>", re.I | re.S
)
_HTML_IMG = re.compile(r"<img\s[^>]*?>", re.IGNORECASE)
_ATTR = re.compile(r"(\w+)\s*=\s*[\"']([^\"']*)[\"']")
_REF_DEF = re.compile(r"^\s*\[([^\]]+)\]:\s*(\S+)", re.MULTILINE)

_VANITY_RE = re.compile(
    r"\b(stars?|stargazers|downloads?|forks?|watchers|made[ _-]?with|chat|discord|gitter|"
    r"slack|twitter|follow|visitors|hits|sponsors?|contributors)\b",
    re.IGNORECASE,
)
_WORKFLOW_BADGE_RE = re.compile(r"/actions/workflows/([^/?#]+)/badge\.svg", re.IGNORECASE)
_SHIELDS_WORKFLOW_RE = re.compile(
    r"shields\.io/(?:github|gitea)/actions/workflow/status/[^/]+/[^/]+/([^/?#]+)", re.IGNORECASE
)
_STATIC_HOST_RE = re.compile(r"(img\.shields\.io/badge/|badgen\.net/badge/)", re.IGNORECASE)
_DYNAMIC_LICENSE_RE = re.compile(r"/(github|gitea|gitlab)/license/", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Badge:
    alt: str
    img: str
    link: str
    kind: str


@dataclass(frozen=True, slots=True)
class BadgeFacts:
    """What Hangar found for the repo, that badges are cross-checked against.

    ``workflow_files``: basenames of the repo's workflow files; None when they could not be
    read. The tri-states are each check's own determination (``unknown`` when it was not
    determined). ``rust``: whether ``Cargo.toml`` is at the root; None when unknown.
    """

    workflow_files: frozenset[str] | None
    code_scanning: Tri
    security_md: Tri
    license: Tri
    license_spdx: str | None
    rust: bool | None


@dataclass(slots=True)
class BadgeResult:
    outcome: Outcome
    detail: str
    problems: list[str] = field(default_factory=list)
    uncertain: list[str] = field(default_factory=list)


def tri(check_id: str, fails: set[str], unknowns: set[str], evaluated: set[str]) -> Tri:
    """A check's own determination, as a tri-state."""
    if check_id in fails:
        return "fail"
    if check_id in unknowns or check_id not in evaluated:
        return "unknown"
    return "pass"


def _norm(text: str) -> str:
    # shields.io escapes "-" as "--" and " " as "_" or "%20" in static badge paths.
    return unquote(text).replace("--", "\x00").replace("_", " ").replace("\x00", "-").lower()


def classify(alt: str, img: str, link: str) -> str:
    text = _norm(f"{alt} {img}")
    lnk = link.lower()
    if _VANITY_RE.search(text):
        return "vanity"
    if "codeql" in text or "codeql" in lnk:
        return "codeql"
    if (
        _WORKFLOW_BADGE_RE.search(img)
        or _SHIELDS_WORKFLOW_RE.search(img)
        or re.search(r"\b(ci|build|tests?)\b", alt.lower())
    ):
        return "ci"
    if re.search(r"coverage|codecov|coveralls", text):
        return "coverage"
    if "security" in alt.lower() or lnk.rstrip("/").endswith("security.md"):
        return "security"
    if re.search(r"licen[cs]e", text):
        return "license"
    if re.search(r"\bmsrv\b|rust[- ]version|\brustc\b", text):
        return "msrv"
    if re.search(r"release|/v/tag/|\bversion\b|/v/", text):
        return "release"
    return "other"


def find_block(readme: str) -> tuple[str | None, str | None]:
    """``(block_text, problem)``: the badge block's text, or why there is no valid block."""
    lines = readme.splitlines()
    title_at = None
    for i, line in enumerate(lines):
        if _H1_RE.match(line.strip()) or (
            i > 0 and lines[i - 1].strip() and _SETEXT_H1_RE.match(line.strip())
        ):
            title_at = i
            break
    open_at = next((i for i, line in enumerate(lines) if _OPEN_RE.search(line)), None)
    if open_at is None:
        return None, "no <!-- Badges --> block"
    if title_at is None or open_at < title_at:
        return None, "the <!-- Badges --> block is not under the title"
    h2_at = next((i for i, line in enumerate(lines) if _H2_RE.match(line.strip())), None)
    if h2_at is not None and h2_at < open_at:
        return None, "the <!-- Badges --> block is not under the title (it follows a section)"
    rest = lines[open_at:]
    # Text after the opening marker on its own line belongs to the block.
    rest[0] = _OPEN_RE.split(rest[0], maxsplit=1)[1]
    body: list[str] = []
    closed = False
    for line in rest:
        if _CLOSE_RE.search(line):
            body.append(_CLOSE_RE.split(line, maxsplit=1)[0])
            closed = True
            break
        body.append(line)
    if not closed:
        # Without a closing marker the block is its badge lines: up to the first blank line
        # after some content.
        out: list[str] = []
        for line in body:
            if not line.strip():
                if any(x.strip() for x in out):
                    break
                continue
            out.append(line)
        body = out
    return "\n".join(body), None


def parse_badges(block: str, readme: str) -> list[Badge]:
    """Every badge in the block, in document order."""
    refs = {k.strip().lower(): v for k, v in _REF_DEF.findall(readme)}
    found: list[tuple[int, Badge]] = []
    taken: list[tuple[int, int]] = []

    def free(start: int, end: int) -> bool:
        return all(end <= a or start >= b for a, b in taken)

    def add(pos: int, end: int, alt: str, img: str, link: str) -> None:
        taken.append((pos, end))
        found.append((pos, Badge(alt, img, link, classify(alt, img, link))))

    for m in _LINKED_MD.finditer(block):
        add(m.start(), m.end(), m["alt"], m["img"], m["link"])
    for m in _LINKED_REF.finditer(block):
        if free(m.start(), m.end()):
            img = refs.get(m["img"].strip().lower(), "")
            link = refs.get(m["link"].strip().lower(), "")
            add(m.start(), m.end(), m["alt"], img, link)
    for m in _HTML_A.finditer(block):
        if not free(m.start(), m.end()):
            continue
        img_tag = _HTML_IMG.search(m["body"])
        if img_tag is None:
            continue
        attrs = {k.lower(): v for k, v in _ATTR.findall(img_tag.group(0))}
        add(m.start(), m.end(), attrs.get("alt", ""), attrs.get("src", ""), m["link"])
    for m in _BARE_MD.finditer(block):
        if free(m.start(), m.end()):
            add(m.start(), m.end(), m["alt"], m["img"], "")
    for m in _HTML_IMG.finditer(block):
        if free(m.start(), m.end()):
            attrs = {k.lower(): v for k, v in _ATTR.findall(m.group(0))}
            add(m.start(), m.end(), attrs.get("alt", ""), attrs.get("src", ""), "")
    return [b for _, b in sorted(found, key=lambda t: t[0])]


def _is_static(badge: Badge) -> bool:
    img = badge.img.lower()
    return bool(_STATIC_HOST_RE.search(img)) or not img.startswith(("http://", "https://"))


def _workflow_of(badge: Badge) -> str | None:
    for rx in (_WORKFLOW_BADGE_RE, _SHIELDS_WORKFLOW_RE):
        m = rx.search(badge.img) or rx.search(badge.link)
        if m:
            return unquote(m.group(1))
    return None


def _names_license(badge: Badge, spdx: str) -> bool:
    text = _norm(f"{badge.alt} {badge.img}")
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(spdx.lower())}(?![a-z0-9])", text))


def evaluate(readme: str, facts: BadgeFacts) -> BadgeResult:
    """Apply the rule to a README's text."""
    block, problem = find_block(readme)
    if block is None:
        return _result([problem or "no badge block"], [])
    badges = parse_badges(block, readme)
    problems: list[str] = []
    uncertain: list[str] = []
    kinds = [b.kind for b in badges]

    for b in badges:
        if b.kind == "vanity":
            problems.append(f"vanity badge '{b.alt or b.img}'")
        elif b.kind in _STATUS_KINDS and _is_static(b):
            problems.append(f"hard-coded {_LABELS[b.kind]} image '{b.alt or b.img}'")

    # Order: canonical kinds by rank, stack-specific after all of them; vanity is reported
    # above and left out of the ordering.
    ranked = [(b, _ORDER.index(b.kind) if b.kind in _ORDER else _STACK_RANK) for b in badges]
    ranked = [(b, r) for b, r in ranked if b.kind != "vanity"]
    for (prev, pr), (cur, cr) in zip(ranked, ranked[1:], strict=False):
        if cr < pr:
            problems.append(f"{_LABELS[cur.kind]} badge comes after {_LABELS[prev.kind]}")
            break

    def need(kind: str, required: bool | None, why: str) -> None:
        present = kind in kinds
        if required is True and not present:
            problems.append(f"missing {_LABELS[kind]} badge ({why})")
        elif required is None and not present:
            uncertain.append(f"whether a {_LABELS[kind]} badge is needed ({why})")

    need("release", True, "every repo")

    # CI: references an existing workflow.
    ci = [b for b in badges if b.kind == "ci"]
    if facts.workflow_files is None:
        if ci:
            uncertain.append("whether the CI badge's workflow exists (workflows unreadable)")
        else:
            uncertain.append("whether a CI badge is needed (workflows unreadable)")
    else:
        need("ci", bool(facts.workflow_files), "the repo has workflows")
        for b in ci:
            wf = _workflow_of(b)
            if wf is None:
                problems.append(f"CI badge '{b.alt or b.img}' does not reference a workflow")
            elif wf not in facts.workflow_files:
                problems.append(f"CI badge references a missing workflow '{wf}'")

    # CodeQL: only when code scanning passes.
    if "codeql" in kinds:
        if facts.code_scanning == "fail":
            problems.append("CodeQL badge although code scanning is not enabled")
        elif facts.code_scanning == "unknown":
            uncertain.append("whether code scanning backs the CodeQL badge")

    # Coverage: only where a floor is gated — not observable, so never decided here.
    if "coverage" in kinds:
        uncertain.append("whether a coverage floor is gated (Hangar cannot observe it)")

    # Security policy.
    if facts.security_md == "pass":
        need("security", True, "SECURITY.md is present")
    elif facts.security_md == "fail":
        if "security" in kinds:
            problems.append("Security policy badge although there is no SECURITY.md")
    elif "security" in kinds:
        uncertain.append("whether SECURITY.md backs the Security policy badge")
    else:
        uncertain.append("whether a Security policy badge is needed (SECURITY.md unknown)")

    # License: present when the license check passes, naming the detected license.
    lic = [b for b in badges if b.kind == "license"]
    if facts.license == "pass":
        need("license", True, "the repo has a license")
        for b in lic:
            if _DYNAMIC_LICENSE_RE.search(b.img):
                continue  # reads the provider's own license detection
            if facts.license_spdx is None:
                uncertain.append("whether the License badge matches (no SPDX id detected)")
            elif not _names_license(b, facts.license_spdx):
                problems.append(
                    f"License badge does not name the detected license {facts.license_spdx}"
                )
    elif facts.license == "fail":
        if lic:
            problems.append("License badge although no license was detected")
    elif lic:
        uncertain.append("whether the License badge matches (license unknown)")
    else:
        uncertain.append("whether a License badge is needed (license unknown)")

    # Stack-specific: MSRV for a Rust crate.
    need("msrv", facts.rust, "Rust crate")
    return _result(problems, uncertain, badges)


def _result(
    problems: list[str], uncertain: list[str], badges: list[Badge] | None = None
) -> BadgeResult:
    if problems:
        return BadgeResult(
            "fail", _clip("README badges: " + "; ".join(problems)), problems, uncertain
        )
    if uncertain:
        return BadgeResult(
            "unknown",
            _clip("README badges: cannot determine " + "; ".join(uncertain)),
            problems,
            uncertain,
        )
    order = ", ".join(_LABELS[b.kind] for b in badges or [])
    return BadgeResult("pass", _clip(f"Badge block in order: {order}"), problems, uncertain)


def _clip(text: str, limit: int = 300) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------------------
# Adapter glue: both adapters' file readers share this shape (``exists`` / ``read_text`` /
# ``index`` / ``_without_tree``), answered from the head commit's tree and the content-addressed
# blob cache (#226) — an unchanged README is not read again.
# --------------------------------------------------------------------------------------
CHECK_ID = "readme_badges"
README_CANDIDATES = ["README.md", "README.rst", "README"]
RUST_MARKER = "Cargo.toml"


async def workflow_files(files: Any) -> frozenset[str] | None:
    """Basenames of the repo's workflow files, or None when they cannot be listed honestly.

    From the head commit's tree when it is complete. Without one, an empty or absent root
    means there are none; anything else (a truncated tree, an unreadable root) is unknown.
    """
    index = files.index
    if index is not None and not index.truncated:
        return frozenset(path.rsplit("/", 1)[-1] for path, _entry in index.workflows)
    if index is None and await files._without_tree() == "absent":
        return frozenset()
    return None


async def detect(
    files: Any,
    *,
    can_files: bool,
    fails: set[str],
    unknowns: set[str],
    evaluated: set[str],
    license_spdx: str | None,
) -> tuple[Outcome, UnknownReason | None, str]:
    """``(outcome, unknown_reason, detail)`` for ``readme_badges`` on one repo.

    Runs after every other check so the cross-checks read this same interrogation's results.
    """
    if not can_files:
        return "unknown", UnknownReason.missing_permission, ""
    readme_path = None
    for path in README_CANDIDATES:
        state = await files.exists(path)
        if state == "unknown":
            return "unknown", UnknownReason.missing_permission, ""
        if state == "present":
            readme_path = path
            break
    if readme_path is None:
        return "fail", None, "README badges: no README, so no badge block"
    text = await files.read_text(readme_path)
    if text is None:
        return (
            "unknown",
            UnknownReason.undeterminable,
            f"README badges: {readme_path} could not be read as text",
        )
    rust_state = await files.exists(RUST_MARKER)
    facts = BadgeFacts(
        workflow_files=await workflow_files(files),
        code_scanning=tri("code_scanning", fails, unknowns, evaluated),
        security_md=tri("security_md", fails, unknowns, evaluated),
        license=tri("license", fails, unknowns, evaluated),
        license_spdx=license_spdx,
        rust=None if rust_state == "unknown" else rust_state == "present",
    )
    result = evaluate(text, facts)
    reason = UnknownReason.undeterminable if result.outcome == "unknown" else None
    return result.outcome, reason, result.detail
