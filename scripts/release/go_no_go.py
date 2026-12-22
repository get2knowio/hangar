#!/usr/bin/env python3
"""Go/no-go tooling for a Hangar release candidate (spec 017).

Standard library only. It records, checks and recommends; it never publishes:

* ``freeze``          — the frozen inputs of one rehearsal leg: image, digest (or local image ID),
                        revision and the git object ids of the docs, quickstart, announcement draft
                        and ledger.
* ``record``          — aggregate the per-platform component reports into one go/no-go record with
                        a recommendation: ``no-go``, ``hold`` or ``ready-for-owner-decision``. Never
                        ``go``: only the owner's decision record can authorize publication.
* ``promises``        — list announcement promises (``<!-- claim: ID -->``) whose ledger claim is
                        unknown or not verified.
* ``check-decision``  — validate a decision record; promote and announce are separate approvals.
* ``verify-public``   — after the owner promotes and before anyone posts: the public tag resolves to
                        the approved digest on every claimed platform, and the published quickstart is
                        byte-identical to the rehearsed one (anonymous, read-only).

Exit codes: 0 success, 1 check failed / not verified / no-go, 2 invalid input, 3 network error.
Contracts: specs/017-go-no-go-rehearsal/contracts/.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import promotion  # noqa: E402
import release_ledger  # noqa: E402

LEDGER = ROOT / "docs" / "release" / "ledger.toml"
PLATFORMS = ROOT / "deploy" / "platforms.json"
UPGRADE_STARTS = ROOT / "deploy" / "upgrade-starts.json"
ANNOUNCEMENT = ROOT / "docs" / "release" / "announcement-draft.md"
IMAGE_REPO = "ghcr.io/get2knowio/hangar"
SOURCE_REPO = "get2knowio/hangar"
RAW_BASE = "https://raw.githubusercontent.com"

# The documents whose exact revision is frozen with the candidate (FR-001). `docs` is a tree.
FROZEN_PATHS = (
    "docs",
    "docs/quickstart.md",
    "deploy/quickstart/compose.yaml",
    "deploy/quickstart/demo.compose.yaml",
    "docs/release/announcement-draft.md",
    "docs/release/ledger.toml",
)
# The published files `verify-public` compares with the frozen ones.
PUBLIC_FILES = (
    "docs/quickstart.md",
    "deploy/quickstart/compose.yaml",
    "deploy/quickstart/demo.compose.yaml",
)
COMPOSE_FILES = (
    "deploy/quickstart/compose.yaml",
    "deploy/quickstart/demo.compose.yaml",
)

RECOMMENDATIONS = ("no-go", "hold", "ready-for-owner-decision")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CLAIM_MARKER = re.compile(r"<!--\s*claim:\s*([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\s*-->")

# The ten rehearsal steps the prompt names, and the component steps that prove each
# (contracts/go-no-go-cli.md). Every component step listed here is REQUIRED in every leg. A
# "recovery" step is required from EVERY starting release in deploy/upgrade-starts.json: each
# start is its own component, ``recovery@<release>``, read from the report whose ``from`` names it.
REHEARSAL: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "clean install",
        tuple(
            ("journey", s) for s in ("fetch", "demo-up", "ui:demo", "env", "up", "health", "verify")
        ),
    ),
    (
        "protected access",
        (("operator", "protected-access"), ("recovery", "restore-clean-instance")),
    ),
    ("scoped sync", (("operator", "scoped-sync"),)),
    ("stale-data recovery", (("operator", "stale-data-recovery"),)),
    ("score explanation", (("operator", "score-explanation"),)),
    ("one reviewed PR", (("operator", "reviewed-pr"),)),
    ("verified pass", (("operator", "verified-pass"),)),
    ("audit review", (("operator", "audit-review"),)),
    (
        "backup restore",
        (
            ("recovery", "backup-pre-upgrade"),
            ("recovery", "restore-clean-instance"),
            ("recovery", "rollback"),
        ),
    ),
    (
        "upgrade",
        (
            ("recovery", "upgrade-1"),
            ("recovery", "restart-noop"),
            ("recovery", "upgrade-2"),
        ),
    ),
)
COMPONENT_FILES = {
    "journey": "journey-report.json",
    "operator": "operator-rehearsal.json",
    "recovery": "rehearsal-report.json",
}


def upgrade_starts(path: Path = UPGRADE_STARTS) -> tuple[str, ...]:
    """The starting releases the recovery rehearsal must run from (deploy/upgrade-starts.json)."""
    try:
        doc = json.loads(path.read_text())
        releases = tuple(str(s["release"]) for s in doc["starts"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise InputError(f"{path}: unreadable starting releases ({exc})") from exc
    if not releases or len(set(releases)) != len(releases):
        raise InputError(f"{path}: starting releases must be non-empty and unique: {releases}")
    return releases


def recovery_component(release: str) -> str:
    return f"recovery@{release}"


def _components(component: str, starts: Sequence[str]) -> list[str]:
    return [recovery_component(r) for r in starts] if component == "recovery" else [component]


# What no automated run can supply (spec 017 scope rule). Always listed until the owner's decision
# record carries the evidence; the recommendation is therefore at most `hold` from CI.
OWNER_HELD = (
    "Rehearsal against the final release digest with an authorized real fleet (real provider, "
    "real credentials), including every `supported` support-matrix row.",
    "Testers: at least one first-time self-hoster and one upgrading operator follow the frozen "
    "docs and record feedback (docs/release/tester-feedback.template.md).",
    "Owner sign-off: a decision record (docs/release/decision-record.template.toml) with "
    "separate promote and announce approvals, checked by `go_no_go.py check-decision`.",
    "First-day and first-week coverage assignees for install failures, provider errors, "
    "incorrect writes and security reports.",
)


class InputError(Exception):
    """Invalid input (exit 2)."""


class NetworkError(Exception):
    """Network or registry failure (exit 3)."""


def utc() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------------------
# git objects
# --------------------------------------------------------------------------------------


def blob_id(data: bytes) -> str:
    """The git blob id of ``data`` (what ``git hash-object`` prints)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _git(args: Sequence[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise InputError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def git_objects(
    revision: str, repo: Path = ROOT, paths: Sequence[str] = FROZEN_PATHS
) -> dict[str, str]:
    """{path: object id} at ``revision``; a missing path is an input error."""
    return {p: _git(["rev-parse", f"{revision}:{p}"], repo) for p in paths}


# --------------------------------------------------------------------------------------
# freeze
# --------------------------------------------------------------------------------------


def _image_id(image: str) -> str:
    proc = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise InputError(f"image {image!r} is not present: {proc.stderr.strip()}")
    return proc.stdout.strip()


def freeze(
    image: str,
    platform: str,
    revision: str | None = None,
    repo: Path = ROOT,
    image_id: Callable[[str], str] = _image_id,
) -> dict[str, Any]:
    """The frozen inputs of one leg (FR-001). A digest is recorded only when the reference names
    one; a local build is recorded by image ID and marked as not a release digest."""
    rev = revision or _git(["rev-parse", "HEAD"], repo)
    if not SHA_RE.match(rev):
        rev = _git(["rev-parse", f"{rev}^{{commit}}"], repo)
    digest = image.rsplit("@", 1)[1] if "@" in image else None
    if digest is not None and not DIGEST_RE.match(digest):
        raise InputError(f"{image!r} names a malformed digest")
    return {
        "image": image,
        "digest": digest,
        "image_id": image_id(image),
        "release_digest": digest is not None,
        "revision": rev,
        "platform": platform,
        "objects": git_objects(rev, repo),
        "frozen_at": utc(),
    }


# --------------------------------------------------------------------------------------
# ledger, promises
# --------------------------------------------------------------------------------------


def claim_status(ledger: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in ledger.get("claim", []) if isinstance(c, dict) and "id" in c}


@dataclass(frozen=True)
class Promise:
    surface: str
    line: int
    claim: str
    status: str  # the claim's status, or "unknown"


def promises(surfaces: Iterable[Path], ledger: Mapping[str, Any]) -> list[Promise]:
    """Every claim-marked promise on the surfaces that the ledger does not back as verified."""
    claims = claim_status(ledger)
    out: list[Promise] = []
    for surface in surfaces:
        for number, line in enumerate(surface.read_text().splitlines(), start=1):
            for claim_id in CLAIM_MARKER.findall(line):
                status = str(claims.get(claim_id, {}).get("status", "unknown"))
                if status != "verified":
                    out.append(Promise(_rel(surface), number, claim_id, status))
    return out


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def unresolved_risks(ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every gating claim of the adopted decision that is not verified."""
    decisions = [d for d in ledger.get("decision", []) if isinstance(d, dict)]
    adopted = next((d for d in decisions if d.get("status") == "adopted"), None)
    if adopted is None:
        raise InputError("the ledger has no adopted decision")
    claims = claim_status(ledger)
    risks = []
    for claim_id in adopted.get("gating", []):
        claim = claims.get(claim_id, {})
        status = str(claim.get("status", "unknown"))
        if status != "verified":
            risks.append(
                {
                    "claim": claim_id,
                    "title": claim.get("title", "(missing from the ledger)"),
                    "status": status,
                    "follow_up": list(claim.get("follow_up", [])),
                }
            )
    return risks


def matrix_paths(ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Optional paths: every support-matrix row, and what the rehearsal does about it. A
    `supported` row promises a path, so it needs a real-provider run at the final digest
    (owner-held); any other row is not promised and may not be announced."""
    rows = []
    for row in ledger.get("matrix", []):
        cls = row.get("classification")
        rows.append(
            {
                k: row.get(k)
                for k in (
                    "path",
                    "permission",
                    "access_mode",
                    "database",
                    "arch",
                    "classification",
                )
            }
            | {
                "rehearsal": (
                    "owner-held: real-provider run at the final digest"
                    if cls == "supported"
                    else "not promised; not rehearsed for the announcement"
                )
            }
        )
    return rows


# --------------------------------------------------------------------------------------
# record
# --------------------------------------------------------------------------------------


@dataclass
class Step:
    component: str
    platform: str
    step: str
    outcome: str  # pass | fail | observed | missing
    seconds: float | None = None
    error: str | None = None
    artifact: str | None = None


@dataclass
class Leg:
    platform: str
    directory: Path
    frozen: dict[str, Any]
    reports: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    report_paths: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise InputError(f"{path}: unreadable JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise InputError(f"{path}: not a JSON object")
    return data


def discover_legs(reports: Path, starts: Sequence[str] | None = None) -> list[Leg]:
    """One leg per ``frozen-inputs.json`` under ``reports``; the component reports are found
    anywhere beneath that leg's directory (first match by path order). Recovery reports are
    matched to their starting release by the ``from`` they record: one per start, and a report
    for an unlisted start or a second one for the same start is a problem, never ignored."""
    starts = tuple(starts) if starts is not None else upgrade_starts()
    legs = []
    for frozen_path in sorted(reports.rglob("frozen-inputs.json")):
        frozen = _load_json(frozen_path)
        leg = Leg(str(frozen.get("platform", "?")), frozen_path.parent, frozen)
        for component, name in COMPONENT_FILES.items():
            found = sorted(frozen_path.parent.rglob(name))
            if component != "recovery":
                leg.reports[component] = _load_json(found[0]) if found else None
                if found:
                    leg.report_paths[component] = str(found[0].relative_to(reports))
                continue
            for release in starts:
                leg.reports[recovery_component(release)] = None
            for path in found:
                report = _load_json(path)
                rel = str(path.relative_to(reports))
                start = report.get("from")
                key = recovery_component(str(start))
                if start not in starts:
                    leg.problems.append(
                        f"{leg.platform}: recovery report {rel} is from {start!r}, "
                        f"not a rehearsed start {list(starts)}"
                    )
                elif leg.reports[key] is not None:
                    leg.problems.append(
                        f"{leg.platform}: more than one recovery report from {start}"
                    )
                else:
                    leg.reports[key] = report
                    leg.report_paths[key] = rel
        legs.append(leg)
    return legs


def _component_steps(component: str, report: Mapping[str, Any]) -> list[tuple[str, str, Any, Any]]:
    """(step, outcome, seconds, error) from each component's own report shape."""
    out = []
    if component == "journey":
        for s in report.get("steps", []):
            outcome = "pass" if s.get("exit") == 0 else "fail"
            out.append((str(s.get("step")), outcome, s.get("seconds"), None))
        if report.get("failed_step"):
            out.append(("(journey)", "fail", None, str(report["failed_step"])))
    elif component == "operator":
        for s in report.get("steps", []):
            out.append(
                (
                    str(s.get("name")),
                    str(s.get("result")),
                    s.get("elapsed_seconds"),
                    s.get("error"),
                )
            )
    else:
        for s in report.get("scenarios", []):
            out.append(
                (
                    str(s.get("name")),
                    str(s.get("result")),
                    s.get("elapsed_seconds"),
                    s.get("error"),
                )
            )
    return out


def _binding_problems(leg: Leg, component: str, report: Mapping[str, Any]) -> list[str]:
    """A report counts only for the frozen candidate: same image, same revision when it says."""
    problems = []
    if report.get("image") != leg.frozen.get("image"):
        problems.append(
            f"{leg.platform} {component}: report is not for the frozen candidate "
            f"(image {report.get('image')!r}, frozen {leg.frozen.get('image')!r})"
        )
    revision = report.get("revision")
    if revision and revision != leg.frozen.get("revision"):
        problems.append(
            f"{leg.platform} {component}: report is not for the frozen candidate "
            f"(revision {revision}, frozen {leg.frozen.get('revision')})"
        )
    platform = report.get("platform")
    if platform and platform != leg.platform:
        problems.append(f"{leg.platform} {component}: report is for platform {platform}")
    return problems


def build_record(
    legs: Sequence[Leg],
    ledger: Mapping[str, Any] | None,
    claimed_platforms: Sequence[str],
    surfaces: Sequence[Path],
    starts: Sequence[str] | None = None,
) -> dict[str, Any]:
    starts = tuple(starts) if starts is not None else upgrade_starts()
    reasons_no_go: list[str] = []
    reasons_hold: list[str] = []
    steps: list[Step] = []

    seen = [leg.platform for leg in legs]
    for platform in claimed_platforms:
        if platform not in seen:
            reasons_no_go.append(f"claimed platform {platform} has no rehearsal leg")
    if len(set(seen)) != len(seen):
        reasons_no_go.append(f"more than one leg for a platform: {seen}")
    if not legs:
        reasons_no_go.append("no rehearsal leg found")

    frozen_ids = set()
    for leg in legs:
        frozen_ids.add(
            (
                leg.frozen.get("revision"),
                json.dumps(leg.frozen.get("objects"), sort_keys=True),
            )
        )
        if not leg.frozen.get("release_digest"):
            reasons_hold.append(
                f"{leg.platform}: local build {leg.frozen.get('image')} "
                f"(image ID {str(leg.frozen.get('image_id'))[:19]}), not a release digest"
            )
        reasons_no_go.extend(leg.problems)
        for component in [c for k in COMPONENT_FILES for c in _components(k, starts)]:
            report = leg.reports.get(component)
            if report is None:
                reasons_no_go.append(f"{leg.platform}: the {component} report is missing")
                continue
            reasons_no_go.extend(_binding_problems(leg, component, report))
            if report.get("result") != "pass":
                reasons_no_go.append(f"{leg.platform}: the {component} rehearsal did not pass")
            kind = "recovery" if component.startswith("recovery@") else component
            for name, outcome, seconds, error in _component_steps(kind, report):
                steps.append(
                    Step(
                        component,
                        leg.platform,
                        name,
                        outcome,
                        seconds,
                        error,
                        leg.report_paths.get(component),
                    )
                )
    if len(frozen_ids) > 1:
        reasons_no_go.append("the legs froze different revisions or documents")

    by_key = {(s.platform, s.component, s.step): s for s in steps}
    rehearsal = []
    for name, base_parts in REHEARSAL:
        parts = tuple((c, step) for k, step in base_parts for c in _components(k, starts))
        for leg in legs:
            outcomes = []
            seconds = 0.0
            for component, step in parts:
                got = by_key.get((leg.platform, component, step))
                if got is None:
                    outcomes.append("missing")
                    steps.append(Step(component, leg.platform, step, "missing"))
                    reasons_no_go.append(
                        f"{leg.platform}: {component} step {step!r} missing ({name})"
                    )
                else:
                    outcomes.append(got.outcome)
                    seconds += float(got.seconds or 0)
                    if got.outcome == "fail":
                        reasons_no_go.append(
                            f"{leg.platform}: {component} step {step!r} failed ({name})"
                            + (f": {got.error}" if got.error else "")
                        )
            outcome = (
                "pass"
                if all(o in ("pass", "observed") for o in outcomes)
                else ("missing" if "missing" in outcomes and "fail" not in outcomes else "fail")
            )
            rehearsal.append(
                {
                    "step": name,
                    "platform": leg.platform,
                    "outcome": outcome,
                    "seconds": round(seconds, 1),
                    "evidence": [f"{c}:{s}" for c, s in parts],
                }
            )

    risks: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    matrix: list[dict[str, Any]] = []
    if ledger is None:
        reasons_no_go.append("the ledger could not be read")
    else:
        findings = release_ledger.check(ledger)
        if findings:
            reasons_no_go.append(f"the ledger fails its own check ({len(findings)} findings)")
        risks = unresolved_risks(ledger)
        if risks:
            reasons_hold.append(f"{len(risks)} gating claim(s) are not verified")
        unsupported = [p.__dict__ for p in promises(surfaces, ledger)]
        if unsupported:
            reasons_hold.append(
                f"{len(unsupported)} unsupported promise(s) on the announcement surface"
            )
        matrix = matrix_paths(ledger)
    if OWNER_HELD:
        reasons_hold.append(f"{len(OWNER_HELD)} owner-held item(s) are open")

    failures = [s.__dict__ for s in steps if s.outcome in ("fail", "missing")]
    if reasons_no_go:
        recommendation = "no-go"
    elif reasons_hold:
        recommendation = "hold"
    else:  # unreachable while OWNER_HELD is non-empty; kept so the rule is explicit
        recommendation = "ready-for-owner-decision"
    assert recommendation in RECOMMENDATIONS
    return {
        "recommendation": recommendation,
        "reasons": reasons_no_go if reasons_no_go else reasons_hold,
        "note": (
            "This record recommends; it does not authorize. Publication needs the owner's "
            "decision record with separate promote and announce approvals."
        ),
        "frozen": {leg.platform: leg.frozen for leg in legs},
        "rehearsal": rehearsal,
        "steps": [s.__dict__ for s in steps],
        "failures": failures,
        "unresolved_risks": risks,
        "unsupported_promises": unsupported,
        "owner_held": list(OWNER_HELD),
        "optional_paths": {
            "platforms": [{"platform": p, "rehearsed": p in seen} for p in claimed_platforms],
            "matrix": matrix,
        },
        "generated_at": utc(),
    }


def render_record(record: Mapping[str, Any]) -> str:
    lines = [
        f"# Go/no-go record — recommendation: **{record['recommendation']}**",
        "",
        f"_{record['note']}_",
        "",
        "## Why",
        "",
        *[f"- {r}" for r in record["reasons"]],
        "",
        "## Frozen inputs",
        "",
        "| Platform | Image | Digest | Revision | Announcement draft | Quickstart |",
        "|---|---|---|---|---|---|",
    ]
    for platform, f in record["frozen"].items():
        objs = f.get("objects", {})
        digest = f.get("digest") or f"local build (image ID `{str(f.get('image_id'))[:19]}`)"
        lines.append(
            f"| {platform} | `{f.get('image')}` | {digest} | `{str(f.get('revision'))[:12]}` | "
            f"`{str(objs.get('docs/release/announcement-draft.md'))[:12]}` | "
            f"`{str(objs.get('docs/quickstart.md'))[:12]}` |"
        )
    lines += [
        "",
        "## Rehearsal",
        "",
        "| Step | Platform | Outcome | Seconds | Evidence |",
        "|---|---|---|---|---|",
    ]
    for r in record["rehearsal"]:
        lines.append(
            f"| {r['step']} | {r['platform']} | {r['outcome']} | {r['seconds']} | {', '.join(r['evidence'])} |"
        )
    if record["failures"]:
        lines += ["", "## Failures", ""]
        for f in record["failures"]:
            lines.append(
                f"- {f['platform']} {f['component']}:{f['step']} — {f['outcome']}"
                + (f": {f['error']}" if f.get("error") else "")
            )
    lines += ["", "## Unresolved risks (gating claims not verified)", ""]
    lines += [
        f"- `{r['claim']}` {r['title']} — {r['status']} ({', '.join(r['follow_up'])})"
        for r in record["unresolved_risks"]
    ] or ["- none"]
    lines += ["", "## Unsupported promises", ""]
    lines += [
        f"- {p['surface']}:{p['line']} `{p['claim']}` ({p['status']})"
        for p in record["unsupported_promises"]
    ] or ["- none"]
    lines += [
        "",
        "## Owner-held",
        "",
        *[f"- {o}" for o in record["owner_held"]],
        "",
        "## Optional paths",
        "",
    ]
    for p in record["optional_paths"]["platforms"]:
        lines.append(
            f"- platform {p['platform']}: {'rehearsed' if p['rehearsed'] else 'NOT rehearsed'}"
        )
    for m in record["optional_paths"]["matrix"]:
        lines.append(
            f"- {m['path']} {m['permission']} {m['access_mode']} {m['database']} {m['arch']} "
            f"({m['classification']}): {m['rehearsal']}"
        )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------
# decision record
# --------------------------------------------------------------------------------------

AREAS = ("install-failures", "provider-errors", "incorrect-writes", "security-reports")
WINDOWS = ("first-day", "first-week")
DECISION_RECOMMENDATIONS = (*RECOMMENDATIONS, "pending")
DRILL_RESULTS = ("pass", "fail", "pending")
POST_RESULTS = ("verified", "mismatch", "pending")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class Problem:
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.code} {self.message}"


def _approved(approval: Any) -> bool:
    return isinstance(approval, dict) and approval.get("approved") is True


def check_decision(doc: Mapping[str, Any]) -> tuple[list[Problem], dict[str, bool]]:
    """Validate a decision record (contracts/decision-record.md). Returns problems and the
    effective approval state (an approval counts only when the record has no problem)."""
    p: list[Problem] = []

    def need(table: Mapping[str, Any], key: str, kind: type | tuple[type, ...], where: str) -> Any:
        value = table.get(key) if isinstance(table, Mapping) else None
        if not isinstance(value, kind) or isinstance(value, bool) and kind is not bool:
            p.append(
                Problem(
                    "D001",
                    f"{where}.{key} is missing or not {getattr(kind, '__name__', kind)}",
                )
            )
            return None
        return value

    if doc.get("schema_version") != 1:
        p.append(Problem("D001", "schema_version must be 1"))
    need(doc, "id", str, "record")
    owner = need(doc, "owner", str, "record")
    cand = need(doc, "candidate", dict, "record") or {}
    rec = need(doc, "recommendation", dict, "record") or {}
    scope = need(doc, "scope", dict, "record") or {}
    risks = need(doc, "risk", list, "record") or []
    links = need(doc, "public_links", dict, "record") or {}
    drill = need(doc, "rollback_drill", dict, "record") or {}
    testers = need(doc, "tester", list, "record") or []
    coverage = need(doc, "coverage", list, "record") or []
    post = need(doc, "post_promotion", dict, "record") or {}
    unsupported = doc.get("unsupported_promises")
    if not isinstance(unsupported, int) or isinstance(unsupported, bool):
        p.append(Problem("D001", "record.unsupported_promises is missing or not an int"))
        unsupported = -1
    approvals = need(doc, "approvals", dict, "record") or {}
    promote = need(approvals, "promote", dict, "approvals") or {}
    announce = need(approvals, "announce", dict, "approvals") or {}

    version = need(cand, "version", str, "candidate")
    digest = need(cand, "digest", str, "candidate")
    revision = need(cand, "revision", str, "candidate")
    need(cand, "frozen_inputs", str, "candidate")
    value = need(rec, "value", str, "recommendation")
    need(rec, "record", str, "recommendation")
    included = need(scope, "included", list, "scope")
    need(scope, "excluded", list, "scope")
    for key in ("release", "image", "quickstart", "announcement", "security_policy"):
        need(links, key, str, "public_links")
    for key in ("date", "from_digest", "to_digest", "result", "evidence"):
        need(drill, key, str, "rollback_drill")
    for key in ("result", "digest", "evidence", "date"):
        need(post, key, str, "post_promotion")
    for i, risk in enumerate(risks):
        for key in ("risk", "owner", "mitigation", "accepted_by"):
            need(risk, key, str, f"risk[{i}]")
    for i, tester in enumerate(testers):
        for key in ("who", "path", "date", "feedback"):
            need(tester, key, str, f"tester[{i}]")
        need(tester, "blocking", bool, f"tester[{i}]")
    for i, cov in enumerate(coverage):
        for key in ("area", "window", "assignee", "channel", "response"):
            need(cov, key, str, f"coverage[{i}]")
    for name, appr in (("promote", promote), ("announce", announce)):
        need(appr, "approved", bool, f"approvals.{name}")
        for key in ("approver", "date", "digest", "statement"):
            need(appr, key, str, f"approvals.{name}")

    # D002 enums
    if isinstance(value, str) and value not in DECISION_RECOMMENDATIONS:
        p.append(
            Problem(
                "D002",
                f"recommendation.value {value!r} not in {DECISION_RECOMMENDATIONS}",
            )
        )
    if isinstance(drill.get("result"), str) and drill["result"] not in DRILL_RESULTS:
        p.append(
            Problem(
                "D002",
                f"rollback_drill.result {drill['result']!r} not in {DRILL_RESULTS}",
            )
        )
    if isinstance(post.get("result"), str) and post["result"] not in POST_RESULTS:
        p.append(
            Problem(
                "D002",
                f"post_promotion.result {post['result']!r} not in {POST_RESULTS}",
            )
        )
    for i, cov in enumerate(coverage):
        if isinstance(cov, dict):
            if cov.get("area") not in AREAS:
                p.append(Problem("D002", f"coverage[{i}].area {cov.get('area')!r} not in {AREAS}"))
            if cov.get("window") not in WINDOWS:
                p.append(
                    Problem(
                        "D002",
                        f"coverage[{i}].window {cov.get('window')!r} not in {WINDOWS}",
                    )
                )
    if isinstance(version, str) and not VERSION_RE.match(version):
        p.append(Problem("D002", f"candidate.version {version!r} is not X.Y.Z[-pre]"))

    # D003 owner and scope
    if isinstance(owner, str) and not owner.strip():
        p.append(Problem("D003", "owner is empty"))
    if isinstance(included, list) and not included:
        p.append(Problem("D003", "scope.included is empty"))

    # D004 digests and revisions
    digests = {
        "candidate.digest": digest,
        "rollback_drill.from_digest": drill.get("from_digest"),
        "rollback_drill.to_digest": drill.get("to_digest"),
        "post_promotion.digest": post.get("digest"),
        "approvals.promote.digest": promote.get("digest"),
        "approvals.announce.digest": announce.get("digest"),
    }
    for label, d in digests.items():
        if isinstance(d, str) and d and not DIGEST_RE.match(d):
            p.append(Problem("D004", f"{label} is not sha256:<64 hex>"))
    if isinstance(revision, str) and revision and not SHA_RE.match(revision):
        p.append(Problem("D004", "candidate.revision is not 40 lowercase hex"))

    promote_on = _approved(promote)
    announce_on = _approved(announce)
    for name, appr, on in (
        ("promote", promote, promote_on),
        ("announce", announce, announce_on),
    ):
        if on and not all(
            isinstance(appr.get(k), str) and appr[k].strip()
            for k in ("approver", "date", "digest", "statement")
        ):
            p.append(
                Problem(
                    "D005",
                    f"approvals.{name} is approved but lacks approver, date, digest or statement",
                )
            )

    if promote_on:
        if promote.get("digest") != digest or not digest:
            p.append(Problem("D006", "the promote approval's digest is not the candidate digest"))
        if value in ("no-go", "pending"):
            p.append(Problem("D007", f"promote approved while the recommendation is {value!r}"))
        if drill.get("result") != "pass":
            p.append(Problem("D008", "promote approved without a passing rollback drill"))
    if announce_on:
        if not promote_on or announce.get("digest") != promote.get("digest"):
            p.append(
                Problem(
                    "D009",
                    "announce approved without a promote approval for the same digest",
                )
            )
        if post.get("result") != "verified" or post.get("digest") != announce.get("digest"):
            p.append(
                Problem(
                    "D010",
                    "announce approved without a verified post-promotion check of that digest",
                )
            )
        assigned = {
            (c.get("area"), c.get("window"))
            for c in coverage
            if isinstance(c, dict) and isinstance(c.get("assignee"), str) and c["assignee"].strip()
        }
        missing = [f"{a}/{w}" for a in AREAS for w in WINDOWS if (a, w) not in assigned]
        if missing:
            p.append(
                Problem(
                    "D011",
                    f"announce approved while coverage is unassigned: {', '.join(missing)}",
                )
            )
        if unsupported != 0:
            p.append(
                Problem(
                    "D012",
                    f"announce approved with unsupported_promises = {unsupported}",
                )
            )
        empty = [k for k, v in links.items() if not (isinstance(v, str) and v.strip())]
        if empty:
            p.append(Problem("D017", f"announce approved while public links are empty: {empty}"))
    if promote_on or announce_on:
        if any(isinstance(t, dict) and t.get("blocking") is True for t in testers):
            p.append(Problem("D013", "approved while a tester reported a blocking problem"))
        if any(isinstance(r, dict) and not str(r.get("accepted_by", "")).strip() for r in risks):
            p.append(Problem("D014", "approved while an unresolved risk has not been accepted"))
        if not testers:
            p.append(Problem("D016", "approved with no tester feedback recorded"))

    for text in release_ledger._walk_strings(dict(doc)):
        if any(pat.search(text) for pat in release_ledger.SECRET_PATTERNS):
            p.append(Problem("D015", "a string value looks like a secret or private key"))
            break

    state = {"promote": promote_on and not p, "announce": announce_on and not p}
    return p, state


# --------------------------------------------------------------------------------------
# verify-public
# --------------------------------------------------------------------------------------


def fetch_raw(url: str) -> bytes | None:
    """GET a public file. None on 404; NetworkError on anything else that is not 200."""
    req = urllib.request.Request(url, headers={"User-Agent": "hangar-go-no-go/1"})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=30) as res:  # noqa: S310
            return bytes(res.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise NetworkError(f"GET {url} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise NetworkError(f"GET {url} failed: {exc}") from exc


def claimed_platforms(path: Path = PLATFORMS) -> list[str]:
    return [str(e["platform"]) for e in json.loads(path.read_text())["platforms"]]


def verify_public(
    version: str,
    digest: str,
    registry: Any,
    platforms: Sequence[str],
    get: Callable[[str], bytes | None],
    frozen: Mapping[str, Any] | None = None,
    source_repo: str = SOURCE_REPO,
    image_repo: str = IMAGE_REPO,
) -> dict[str, Any]:
    """Read-only checks of what the public can reach (FR-010). ``registry`` needs only
    ``digest_of`` and ``get_manifest``; it is never asked to write."""
    if not VERSION_RE.match(version):
        raise InputError(f"{version!r} is not X.Y.Z[-pre]")
    if not DIGEST_RE.match(digest):
        raise InputError(f"{digest!r} is not sha256:<64 hex>")
    checks: list[dict[str, Any]] = []

    def add(check: str, ok: bool, observed: Any) -> None:
        checks.append({"check": check, "ok": bool(ok), "observed": observed})

    try:
        got = registry.digest_of(version)
        add(f"tag {version} resolves to the approved digest", got == digest, got)
        manifest = registry.get_manifest(digest)
        listed: dict[str, str] = {}
        if manifest is not None:
            try:
                listed = promotion.platform_digests(json.loads(manifest[0]))
            except ValueError:
                listed = {}
        missing = [p for p in platforms if p not in listed]
        add(
            "the index lists every claimed platform",
            manifest is not None and not missing,
            sorted(listed) or None,
        )
    except promotion.RegistryError as exc:
        raise NetworkError(str(exc)) from exc

    objects = (frozen or {}).get("objects", {})
    pinned = f"{image_repo}:{version}"
    for path in PUBLIC_FILES:
        url = f"{RAW_BASE}/{source_repo}/v{version}/{path}"
        body = get(url)
        if body is None:
            add(f"{path} is published at v{version}", False, "404")
            continue
        add(f"{path} is published at v{version}", True, blob_id(body))
        if path in COMPOSE_FILES:
            add(f"{path} pins {pinned}", pinned in body.decode("utf-8", "replace"), None)
        if frozen is not None:
            want = objects.get(path)
            add(
                f"{path} is the rehearsed revision",
                blob_id(body) == want,
                {"published": blob_id(body), "frozen": want},
            )
    result = "verified" if all(c["ok"] for c in checks) else "mismatch"
    return {
        "result": result,
        "version": version,
        "digest": digest,
        "repo": image_repo,
        "checks": checks,
        "verified_at": utc(),
    }


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _load_ledger(path: Path) -> dict[str, Any] | None:
    try:
        return release_ledger.load(path)
    except Exception:  # noqa: BLE001 - an unreadable ledger is a no-go, recorded as such
        return None


def _cmd_freeze(args: argparse.Namespace) -> int:
    data = freeze(args.image, args.platform, args.revision)
    text = json.dumps(data, indent=2) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text)
    print(text, end="")
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    legs = discover_legs(Path(args.reports))
    ledger = _load_ledger(Path(args.ledger))
    surfaces = [Path(s) for s in (args.surface or [str(ANNOUNCEMENT)])]
    record = build_record(legs, ledger, claimed_platforms(Path(args.platforms_file)), surfaces)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "go-no-go-record.json").write_text(json.dumps(record, indent=2) + "\n")
    md = render_record(record)
    (out / "go-no-go-record.md").write_text(md)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(md)
    print(f"recommendation: {record['recommendation']}")
    for reason in record["reasons"]:
        print(f"  - {reason}")
    return 1 if record["recommendation"] == "no-go" else 0


def _cmd_promises(args: argparse.Namespace) -> int:
    ledger = release_ledger.load(Path(args.ledger))
    found = promises([Path(s) for s in args.surfaces], ledger)
    if args.json:
        print(json.dumps([f.__dict__ for f in found], indent=2))
    else:
        for f in found:
            print(f"{f.surface}:{f.line} {f.claim} {f.status}")
        print(f"{len(found)} unsupported promise(s)")
    return 1 if found else 0


def _cmd_check_decision(args: argparse.Namespace) -> int:
    try:
        with open(args.path, "rb") as fh:
            doc = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"D001 cannot read {args.path}: {exc}")
        return 1
    problems, state = check_decision(doc)
    for name in ("promote", "announce"):
        print(f"{name}: {'approved' if state[name] else 'not approved'}")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


def _cmd_verify_public(args: argparse.Namespace) -> int:
    frozen = _load_json(Path(args.frozen)) if args.frozen else None
    host, name = promotion.split_repo(args.repo)
    result = verify_public(
        args.version,
        args.digest,
        promotion.Registry.for_repo(args.repo),
        claimed_platforms(Path(args.platforms_file)),
        fetch_raw,
        frozen,
        args.source_repo,
        f"{host}/{name}",
    )
    print(json.dumps(result, indent=2))
    return 0 if result["result"] == "verified" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("freeze", help="record the frozen inputs of one rehearsal leg")
    p.add_argument("--image", required=True)
    p.add_argument("--platform", required=True)
    p.add_argument("--revision")
    p.add_argument("--out")
    p.set_defaults(func=_cmd_freeze)

    p = sub.add_parser("record", help="aggregate component reports into a go/no-go record")
    p.add_argument("--reports", required=True)
    p.add_argument("--ledger", default=str(LEDGER))
    p.add_argument("--platforms-file", default=str(PLATFORMS))
    p.add_argument("--surface", action="append")
    p.add_argument("--out", default="go-no-go-record")
    p.set_defaults(func=_cmd_record)

    p = sub.add_parser("promises", help="list claim-marked promises the ledger does not verify")
    p.add_argument("surfaces", nargs="+")
    p.add_argument("--ledger", default=str(LEDGER))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_promises)

    p = sub.add_parser("check-decision", help="validate a decision record")
    p.add_argument("path")
    p.set_defaults(func=_cmd_check_decision)

    p = sub.add_parser(
        "verify-public", help="read-only check of the published digest and quickstart"
    )
    p.add_argument("--version", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--repo", default=IMAGE_REPO)
    p.add_argument("--source-repo", default=SOURCE_REPO)
    p.add_argument("--frozen")
    p.add_argument("--platforms-file", default=str(PLATFORMS))
    p.set_defaults(func=_cmd_verify_public)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (InputError, promotion.InputError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except NetworkError as exc:
        print(f"network: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
