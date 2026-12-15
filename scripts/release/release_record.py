#!/usr/bin/env python3
"""Release record for a promoted Hangar image (spec 005, FR-016/FR-018).

Standard library only.

* ``summarize-grype``  — severity counts from grype JSON reports (one per platform).
* ``build``            — write ``release-record.json`` and ``release-record.md``.

The record binds the tag, the source commit, the index and platform digests, the
verification commands, the gate results, the vulnerability summary, the aliases moved (with
the digest each pointed at before, i.e. the previous known-good) and the assurances that are
NOT provided. Exit codes: 0 written, 1 invalid input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
OIDC_ISSUER = "https://token.actions.githubusercontent.com"
WORKFLOW_PATH = ".github/workflows/release.yml"
SEVERITIES = ("critical", "high", "medium", "low", "negligible", "unknown")

# Assurances Hangar's image does NOT provide, and the claim withheld for each (FR-018).
# docs/release/image-verification.md lists the same items; a test keeps them in sync.
ASSURANCES_NOT_PROVIDED: tuple[tuple[str, str], ...] = (
    (
        "Reproducible builds",
        "Rebuilding the same commit is not claimed to give the same digest; only the "
        "promoted digest is attested.",
    ),
    (
        "A formal supply-chain (SLSA) level",
        "Provenance is generated and signed, but no SLSA build level is claimed.",
    ),
    (
        "A signed SBOM",
        "The SBOM is attached to the image index by the builder and covered by the build "
        "provenance, but is not separately signed.",
    ),
    (
        "VEX statements",
        "Vulnerability triage decisions are recorded in the repository, not published as VEX.",
    ),
    (
        "A pinned build backend",
        "Runtime dependencies are hash-locked; the wheel's build backend is resolved at "
        "build time.",
    ),
    (
        "Emulated architectures",
        "Only platforms smoke-tested on native hardware are published; none is claimed on "
        "the strength of an emulated build.",
    ),
    (
        "Images published before this pipeline (0.3.11 and earlier)",
        "They carry no signature or provenance and are never reported as known-good.",
    ),
)


class RecordError(Exception):
    pass


def summarize_grype(report: Mapping[str, Any]) -> dict[str, int]:
    counts = dict.fromkeys(SEVERITIES, 0)
    counts["fixable_high_or_critical"] = 0
    for match in report.get("matches") or []:
        vuln = match.get("vulnerability") or {}
        severity = str(vuln.get("severity", "unknown")).lower()
        counts[severity if severity in counts else "unknown"] += 1
        fixed = (vuln.get("fix") or {}).get("state") == "fixed"
        if fixed and severity in ("critical", "high"):
            counts["fixable_high_or_critical"] += 1
    counts["ignored"] = len(report.get("ignoredMatches") or [])
    return counts


def verify_commands(image: str, digest: str, tag: str, repo_slug: str) -> dict[str, str]:
    ref = f"{image}@{digest}"
    identity = f"https://github.com/{repo_slug}/{WORKFLOW_PATH}@refs/tags/{tag}"
    return {
        "pull": f"docker pull {ref}",
        "signature": (
            f"cosign verify {ref} --certificate-identity '{identity}' "
            f"--certificate-oidc-issuer {OIDC_ISSUER}"
        ),
        "provenance": (
            f"gh attestation verify oci://{ref} --repo {repo_slug} "
            f"--signer-workflow {repo_slug}/{WORKFLOW_PATH} --bundle-from-oci"
        ),
        "sbom": f"docker buildx imagetools inspect {ref} --format '{{{{ json .SBOM }}}}'",
        "buildkit_provenance": (
            f"docker buildx imagetools inspect {ref} --format '{{{{ json .Provenance }}}}'"
        ),
    }


def build_record(
    *,
    image: str,
    tag: str,
    source_sha: str,
    digest: str,
    platform_digests: Mapping[str, str],
    candidate_tag: str,
    run_url: str,
    repo_slug: str,
    prerelease: bool,
    applied_plan: Mapping[str, Any],
    gates: Mapping[str, str],
    vulnerabilities: Mapping[str, Mapping[str, int]],
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    problems: list[str] = []
    if not tag.startswith("v"):
        problems.append(f"tag {tag!r} must start with v")
    if not SHA_RE.match(source_sha):
        problems.append(f"source_sha {source_sha!r} is not 40 lowercase hex")
    if not DIGEST_RE.match(digest):
        problems.append(f"digest {digest!r} is not sha256:<64 hex>")
    if not platform_digests:
        problems.append("platform_digests is empty")
    for platform, pdigest in platform_digests.items():
        if not DIGEST_RE.match(pdigest):
            problems.append(f"platform digest for {platform} is not sha256:<64 hex>")
    failed = {k: v for k, v in gates.items() if v != "success"}
    if failed:
        problems.append(
            f"a record is only written for a promoted digest; gates not green: {failed}"
        )
    version_tag = applied_plan.get("version_tag") or {}
    if version_tag.get("digest") != digest or version_tag.get("tag") != tag[1:]:
        problems.append("the applied plan does not promote this tag and digest")
    if problems:
        raise RecordError("; ".join(problems))
    aliases = [
        {
            "alias": a["alias"],
            "target_version": a["target_version"],
            "target_digest": a["target_digest"],
            "previous_digest": a.get("current_digest"),
            "action": a["action"],
        }
        for a in applied_plan.get("aliases") or []
    ]
    stamp = (now or dt.datetime.now(dt.UTC)).replace(microsecond=0)
    return {
        "schema_version": SCHEMA_VERSION,
        "repository": image,
        "tag": tag,
        "version": tag[1:],
        "prerelease": prerelease,
        "source_sha": source_sha,
        "candidate_tag": candidate_tag,
        "digest": digest,
        "platform_digests": dict(sorted(platform_digests.items())),
        "run_url": run_url,
        "gates": dict(gates),
        "vulnerabilities": {k: dict(v) for k, v in sorted(vulnerabilities.items())},
        "version_tag_action": version_tag.get("action"),
        "aliases": aliases,
        "attestations": {
            "sbom": "BuildKit SPDX SBOM attached to the image index",
            "provenance": [
                "BuildKit provenance (mode=max) attached to the image index",
                "GitHub artifact attestation (Sigstore-signed), pushed to the registry",
            ],
            "signature": "cosign keyless signature bound to the release workflow at this tag",
        },
        "verify": verify_commands(image, digest, tag, repo_slug),
        "assurances_not_provided": [
            {"assurance": a, "withheld_claim": w} for a, w in ASSURANCES_NOT_PROVIDED
        ],
        "generated_at": stamp.isoformat().replace("+00:00", "Z"),
    }


def render_markdown(record: Mapping[str, Any]) -> str:
    lines = [
        f"# Hangar {record['tag']}" + (" (prerelease)" if record["prerelease"] else ""),
        "",
        "## Identity",
        "",
        f"- Image: `{record['repository']}:{record['version']}`",
        f"- Index digest: `{record['digest']}`",
        f"- Source commit: `{record['source_sha']}`",
        f"- Built as: `{record['candidate_tag']}` ([run]({record['run_url']}))",
        "",
        "## Platforms",
        "",
        "| Platform | Digest |",
        "|---|---|",
    ]
    lines += [f"| {p} | `{d}` |" for p, d in record["platform_digests"].items()]
    lines += ["", "## Verify", "", "No credentials are needed.", ""]
    for name, command in record["verify"].items():
        lines += [f"**{name}**", "", "```bash", command, "```", ""]
    lines += ["## Gates", "", "| Gate | Result |", "|---|---|"]
    lines += [f"| {g} | {r} |" for g, r in record["gates"].items()]
    lines += ["", "## Vulnerabilities", ""]
    if record["vulnerabilities"]:
        lines += ["| Platform | Critical | High | Medium | Low | Fixable high/critical | Ignored |"]
        lines += ["|---|---|---|---|---|---|---|"]
        for p, c in record["vulnerabilities"].items():
            lines.append(
                f"| {p} | {c.get('critical', 0)} | {c.get('high', 0)} | {c.get('medium', 0)} "
                f"| {c.get('low', 0)} | {c.get('fixable_high_or_critical', 0)} "
                f"| {c.get('ignored', 0)} |"
            )
    else:
        lines.append("No scan reports were attached.")
    lines += ["", "## Aliases", ""]
    if record["aliases"]:
        lines += ["| Alias | Now | Previous digest (previous known-good) | Action |"]
        lines += ["|---|---|---|---|"]
        for a in record["aliases"]:
            prev = f"`{a['previous_digest']}`" if a["previous_digest"] else "none"
            lines.append(f"| `{a['alias']}` | {a['target_version']} | {prev} | {a['action']} |")
    else:
        lines.append("No alias moved (prereleases never move aliases).")
    lines += ["", "## Assurances not provided", ""]
    lines += [
        f"- **{a['assurance']}.** {a['withheld_claim']}" for a in record["assurances_not_provided"]
    ]
    return "\n".join(lines) + "\n"


def _json_arg(value: str, what: str) -> Any:
    try:
        return json.loads(value)
    except ValueError as exc:
        raise RecordError(f"{what} is not JSON: {exc}") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("summarize-grype")
    s.add_argument("reports", nargs="*", help="files named <anything>-<os>_<arch>.json")

    b = sub.add_parser("build")
    for flag in (
        "--image",
        "--tag",
        "--sha",
        "--digest",
        "--platform-digests",
        "--candidate-tag",
        "--run-url",
        "--repo-slug",
        "--plan",
        "--gates",
        "--out-dir",
    ):
        b.add_argument(flag, required=True)
    b.add_argument("--vulnerabilities", default="{}")
    b.add_argument("--prerelease", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "summarize-grype":
            summary: dict[str, dict[str, int]] = {}
            for path in args.reports:
                stem = Path(path).stem.rsplit("-", 1)[-1]
                summary[stem.replace("_", "/")] = summarize_grype(
                    json.loads(Path(path).read_text())
                )
            print(json.dumps(summary, sort_keys=True))
            return 0
        record = build_record(
            image=args.image,
            tag=args.tag,
            source_sha=args.sha,
            digest=args.digest,
            platform_digests=_json_arg(args.platform_digests, "--platform-digests"),
            candidate_tag=args.candidate_tag,
            run_url=args.run_url,
            repo_slug=args.repo_slug,
            prerelease=args.prerelease,
            applied_plan=json.loads(Path(args.plan).read_text()),
            gates=_json_arg(args.gates, "--gates"),
            vulnerabilities=_json_arg(args.vulnerabilities, "--vulnerabilities"),
        )
    except (RecordError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "release-record.json").write_text(json.dumps(record, indent=2) + "\n")
    (out / "release-record.md").write_text(render_markdown(record))
    print(f"wrote {out / 'release-record.json'} and {out / 'release-record.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
