"""Check the links in Hangar's published Markdown (spec 015).

Offline (the default, and what CI runs through the backend test suite): every relative link
and every ``#anchor`` in the published Markdown must resolve. Absolute links are counted, not
fetched, so the check needs no network.

``--external`` additionally fetches each distinct absolute link **anonymously** — no
``Authorization`` header and no token from the environment — which is how an unauthenticated
reader sees the docs. A login wall, rate limit or refused connection is reported as
*unavailable to an unauthenticated reader*, not as broken and not as passing.

    python scripts/check_links.py                 # offline; exit 1 on a broken link
    python scripts/check_links.py --external      # plus anonymous absolute-link fetches

Links to documents another in-flight spec will create are declared in
``scripts/links_pending.txt`` (``path  # owner``). Such a link is accepted only while its target
does not exist; once it exists it is checked like any other link. Contract:
``specs/015-operator-docs/contracts/link-checker.md``.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote, urldefrag

ROOT = Path(__file__).resolve().parents[1]
PENDING = "scripts/links_pending.txt"

# Design history and generated or vendored trees: not published operator documentation.
_EXCLUDED_DIRS = {
    "specs",
    "node_modules",
    ".venv",
    ".git",
    "dist",
    "prototype",
    ".specify",
    ".claude",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}

_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HTML_ANCHOR = re.compile(r"""<a\s+[^>]*?(?:id|name)\s*=\s*["']([^"']+)["']""", re.I)
# [text](target "title") — the target may be wrapped in <>; images ![alt](src) included.
_INLINE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_REFDEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
_CODE_SPAN = re.compile(r"`+[^`]*`+")


class Finding(NamedTuple):
    path: str
    line: int
    target: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.target} — {self.reason}"


def markdown_files(root: Path) -> list[Path]:
    files = []
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root)
        if any(part in _EXCLUDED_DIRS for part in rel.parts[:-1]):
            continue
        files.append(p)
    return files


def _heading_text(raw: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", raw)  # links → their text
    text = re.sub(r"<[^>]+>", "", text)  # inline HTML
    return text.replace("`", "").replace("*", "").replace("~", "")


def slugify(heading: str) -> str:
    """GitHub's heading anchor: lowercase, punctuation dropped, spaces to hyphens."""
    text = _heading_text(heading).strip().lower()
    text = "".join(ch for ch in text if ch.isalnum() or ch in " -_")
    return text.replace(" ", "-")


def _lines_outside_fences(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    fence: str | None = None
    for n, line in enumerate(text.splitlines(), start=1):
        m = _FENCE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            continue
        if fence is None:
            out.append((n, line))
    return out


def slugs(text: str) -> set[str]:
    """Every anchor a Markdown document defines (headings with GitHub's suffixing, HTML ids)."""
    seen: dict[str, int] = {}
    anchors: set[str] = set()
    for _, line in _lines_outside_fences(text):
        m = _HEADING.match(line)
        if m:
            base = slugify(m.group(2))
            count = seen.get(base, 0)
            anchors.add(base if count == 0 else f"{base}-{count}")
            seen[base] = count + 1
        anchors.update(a for a in _HTML_ANCHOR.findall(line))
    return anchors


def links(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for n, line in _lines_outside_fences(text):
        stripped = _CODE_SPAN.sub("", line)
        for m in _INLINE.finditer(stripped):
            found.append((n, m.group(1).strip("<>")))
        ref = _REFDEF.match(stripped)
        if ref:
            found.append((n, ref.group(1).strip("<>")))
    return found


def _is_external(target: str) -> bool:
    return bool(re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I))


def load_pending(root: Path) -> dict[str, str]:
    path = root / PENDING
    if not path.exists():
        return {}
    pending: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        entry, _, owner = raw.partition("#")
        entry = entry.strip()
        if entry:
            pending[entry] = owner.strip() or "unspecified"
    return pending


def check(root: Path = ROOT) -> list[Finding]:
    """Broken relative links and anchors in the published Markdown under ``root``."""
    root = root.resolve()
    pending = load_pending(root)
    findings: list[Finding] = []
    anchor_cache: dict[Path, set[str]] = {}

    def anchors_of(p: Path) -> set[str]:
        if p not in anchor_cache:
            anchor_cache[p] = slugs(p.read_text(encoding="utf-8"))
        return anchor_cache[p]

    for md in markdown_files(root):
        rel_md = md.relative_to(root).as_posix()
        for line, target in links(md.read_text(encoding="utf-8")):
            if not target or _is_external(target):
                continue
            path_part, fragment = urldefrag(target)
            path_part = unquote(path_part)
            if path_part.startswith("/"):
                dest = (root / path_part.lstrip("/")).resolve()
            elif path_part:
                dest = (md.parent / path_part).resolve()
            else:
                dest = md
            try:
                rel_dest = dest.relative_to(root).as_posix()
            except ValueError:
                findings.append(Finding(rel_md, line, target, "points outside the repository"))
                continue
            if not dest.exists():
                if rel_dest in pending:
                    continue
                findings.append(Finding(rel_md, line, target, "file does not exist"))
                continue
            if fragment and dest.is_file() and dest.suffix == ".md":
                if unquote(fragment).lower() not in anchors_of(dest):
                    findings.append(
                        Finding(rel_md, line, target, f"no heading or anchor '#{fragment}'")
                    )
    return findings


def stale_pending(root: Path = ROOT) -> list[str]:
    root = root.resolve()
    return [p for p in load_pending(root) if (root / p).exists()]


def external_links(root: Path = ROOT) -> dict[str, list[str]]:
    urls: dict[str, list[str]] = {}
    for md in markdown_files(root.resolve()):
        rel_md = md.relative_to(root.resolve()).as_posix()
        for line, target in links(md.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://")):
                urls.setdefault(urldefrag(target)[0], []).append(f"{rel_md}:{line}")
    return urls


def fetch_status(url: str, timeout: float) -> int | str:
    """An anonymous request's status code, or a short error string. Never sends credentials."""
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(
            url, method=method, headers={"User-Agent": "hangar-link-check"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - http(s) only
                return int(resp.status)
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (405, 501):
                continue
            return int(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return type(exc).__name__
    return "no-response"


def classify(status: int | str) -> str:
    if isinstance(status, int):
        if 200 <= status < 400:
            return "ok"
        if status in (404, 410):
            return "broken"
        return "unavailable"
    return "unavailable"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", nargs="?", default="check", choices=["check"])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--external", action="store_true")
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args(argv)

    findings = check(args.root)
    for f in findings:
        print(f)
    for p in stale_pending(args.root):
        print(f"note: stale pending entry (now exists, checked normally): {p}")
    files = markdown_files(args.root.resolve())
    print(f"relative links: {len(findings)} broken across {len(files)} Markdown files")

    broken_external = 0
    if args.external:
        urls = external_links(args.root)
        tally = {"ok": 0, "broken": 0, "unavailable": 0}
        for url, where in sorted(urls.items()):
            status = fetch_status(url, args.timeout)
            verdict = classify(status)
            tally[verdict] += 1
            if verdict != "ok":
                label = "broken" if verdict == "broken" else "unavailable unauthenticated"
                print(f"{label}: {url} ({status}) — {', '.join(where[:3])}")
        broken_external = tally["broken"]
        print(
            f"external links: {tally['ok']} ok, {tally['broken']} broken, "
            f"{tally['unavailable']} unavailable to an unauthenticated reader"
        )
    return 1 if findings or broken_external else 0


if __name__ == "__main__":
    sys.exit(main())
