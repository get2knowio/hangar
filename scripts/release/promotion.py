#!/usr/bin/env python3
"""Release promotion for the Hangar image (spec 005).

Standard library only. One module holds the whole promotion rule so the release workflow,
the operator commands and the tests all exercise the same code:

* ``classify``        — validate a pushed tag and say whether it is a prerelease.
* ``check-versions``  — the tag version must equal the backend and frontend package versions.
* ``normalize``       — PEP 440 form of a version (what the running app reports).
* ``index``           — per-platform digests of an image index (anonymous).
* ``plan``            — what promoting a digest as a version would do (anonymous, read-only).
* ``publish``         — write the immutable version tag, then converge every alias.
* ``verify``          — every named tag must resolve to the promoted digest (anonymous).
* ``known-good``      — list promoted versions and the previous known-good digest (anonymous).
* ``realign``         — converge the aliases over existing version tags (dry run by default).

The alias rule (contracts/promotion-cli.md): ``latest`` names the highest stable version,
each ``MAJOR`` the highest stable version in that major line, each ``MAJOR.MINOR`` the
highest in that minor line. It is recomputed from registry state on every promotion, so the
order in which runs finish never decides an alias (issue #202). Prereleases never move an
alias. A version tag is written once: an existing tag with another digest is a conflict and
nothing is written.

Exit codes: 0 success, 1 check failed / conflict, 2 invalid input, 3 registry or network error.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

USER_AGENT = "hangar-release-promotion/1"
HTTP_TIMEOUT_SECONDS = 30
DEFAULT_REGISTRY = "ghcr.io"
# A registry's read path can lag its write path: GHCR answered a tag read-back with 404 or the
# previous digest moments after a successful PUT, three times while publishing 0.4.0 (#267).
# Read-backs therefore retry for a bounded time — 6 reads over at most ~31 s — and still fail
# closed when the tag never settles.
SETTLE_ATTEMPTS = 6
SETTLE_BASE_DELAY = 1.0
SETTLE_MAX_DELAY = 16.0
sleep = time.sleep  # seam: tests replace it so a lagging fake costs no wall time
GITHUB_API = "https://api.github.com"
RECORD_ASSET = "release-record.json"

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
STABLE_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
# Semver prerelease (`-rc.1`, `-beta.2`) or PEP 440 attached form (`rc1`, `a1`, `.dev1`).
TAG_RE = re.compile(
    r"^v(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?P<pre>-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
    r"|\.?(?:a|b|rc|alpha|beta|pre|preview|dev)\.?\d+)?$"
)
_PEP440_LABELS = {
    "a": "a",
    "alpha": "a",
    "b": "b",
    "beta": "b",
    "c": "rc",
    "rc": "rc",
    "pre": "rc",
    "preview": "rc",
}
_NORMALIZE_RE = re.compile(
    r"^(?P<release>\d+\.\d+\.\d+)(?:[-.]?(?P<label>a|alpha|b|beta|c|rc|pre|preview|dev)[-.]?(?P<num>\d+))?$"
)

MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class PromotionError(Exception):
    """A check failed or the rule refuses to act (exit 1)."""


class InputError(Exception):
    """Invalid input (exit 2)."""


class RegistryError(Exception):
    """Registry or network failure (exit 3)."""


# --------------------------------------------------------------------------------------
# Versions and tags
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TagInfo:
    tag: str
    version: str
    prerelease: bool
    major: int
    minor: int
    patch: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "version": self.version,
            "prerelease": self.prerelease,
            "major": self.major,
            "minor": self.minor,
            "patch": self.patch,
        }


def classify(tag: str) -> TagInfo:
    """Validate a pushed tag. Raises InputError for anything that is not a version tag."""
    match = TAG_RE.match(tag)
    if not match:
        raise InputError(
            f"{tag!r} is not a release tag. Expected vMAJOR.MINOR.PATCH with an optional "
            "prerelease suffix (v1.2.0-rc.1 or v1.2.0rc1)."
        )
    return TagInfo(
        tag=tag,
        version=tag[1:],
        prerelease=match.group("pre") is not None,
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
    )


def parse_stable(version: str) -> tuple[int, int, int] | None:
    match = STABLE_RE.match(version)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def normalize(version: str) -> str:
    """PEP 440 form of a release or prerelease version (`0.4.0-rc.1` -> `0.4.0rc1`).

    A version this cannot normalize is returned lower-cased and unchanged, so comparing it
    with a normalized form fails rather than matching by accident.
    """
    raw = version.strip().lower()
    match = _NORMALIZE_RE.match(raw)
    if not match:
        return raw
    release, label, num = match.group("release"), match.group("label"), match.group("num")
    if label is None:
        return release
    if label == "dev":
        return f"{release}.dev{int(num)}"
    return f"{release}{_PEP440_LABELS[label]}{int(num)}"


def _pyproject_version(path: Path) -> str | None:
    """The static `project.version`, or None when the version is dynamic (e.g. hatch-vcs)."""
    with path.open("rb") as fh:
        project = tomllib.load(fh).get("project", {})
    if "version" in project.get("dynamic", []):
        return None
    version = project.get("version")
    if not isinstance(version, str) or not version:
        raise InputError(f"{path}: project.version is missing and not declared dynamic")
    return version


def _package_json_version(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(version, str) or not version:
        raise InputError(f"{path}: no version field")
    return version


def check_versions(version: str, pyproject: Path, package_json: Path) -> list[str]:
    """Return mismatch messages (empty when consistent). Compares PEP 440 forms."""
    problems: list[str] = []
    want = normalize(version)
    backend = _pyproject_version(pyproject)
    if backend is not None and normalize(backend) != want:
        problems.append(
            f"backend version {backend!r} ({pyproject}) does not match the tag version {version!r}"
        )
    frontend = _package_json_version(package_json)
    if normalize(frontend) != want:
        problems.append(
            f"frontend version {frontend!r} ({package_json}) does not match the tag version "
            f"{version!r}"
        )
    return problems


def compute_aliases(stable_versions: Iterable[str]) -> dict[str, str]:
    """The alias rule: {alias: target version}. Non-stable inputs are ignored."""
    parsed = sorted(
        {(p, v) for v in stable_versions if (p := parse_stable(v)) is not None},
        key=lambda pv: pv[0],
    )
    aliases: dict[str, str] = {}
    for key, version in parsed:  # ascending, so the highest in each line wins
        aliases["latest"] = version
        aliases[str(key[0])] = version
        aliases[f"{key[0]}.{key[1]}"] = version
    return aliases


# --------------------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes


def fetch(
    method: str,
    url: str,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> Response:
    """One HTTP request. Transport failures raise RegistryError; HTTP errors are returned."""
    req_headers = {"User-Agent": USER_AGENT, **(dict(headers) if headers else {})}
    request = urllib.request.Request(url, method=method, headers=req_headers, data=body)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as resp:  # noqa: S310
            return Response(
                resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
            )
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
        except (http.client.HTTPException, OSError) as read_exc:
            raise RegistryError(str(read_exc)) from read_exc
        return Response(exc.code, {k.lower(): v for k, v in exc.headers.items()}, payload)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise RegistryError(f"{method} {url} failed: {exc}") from exc


def split_repo(ref: str) -> tuple[str, str]:
    """`ghcr.io/owner/name` or `owner/name` -> (host, lowercased name)."""
    ref = ref.strip().removeprefix("https://")
    parts = ref.split("/")
    if len(parts) >= 3 and ("." in parts[0] or ":" in parts[0]):
        host, name = parts[0], "/".join(parts[1:])
    else:
        host, name = DEFAULT_REGISTRY, ref
    if not re.match(r"^[a-z0-9._/-]+$", name.lower()) or "/" not in name:
        raise InputError(f"{ref!r} is not an image repository (expected ghcr.io/owner/name)")
    return host, name.lower()


@dataclass
class Registry:
    """Minimal OCI distribution client. Anonymous unless a write token is supplied."""

    host: str
    name: str
    push_token: str | None = None
    username: str = "x-access-token"
    _bearer: str | None = None
    _digests: dict[str, str | None] = field(default_factory=dict)

    @classmethod
    def for_repo(cls, repo: str, push_token: str | None = None) -> Registry:
        host, name = split_repo(repo)
        return cls(host=host, name=name, push_token=push_token)

    @property
    def image(self) -> str:
        return f"{self.host}/{self.name}"

    def _token(self) -> str:
        if self._bearer is not None:
            return self._bearer
        scope = f"repository:{self.name}:pull" + (",push" if self.push_token else "")
        url = f"https://{self.host}/token?" + urllib.parse.urlencode(
            {"scope": scope, "service": self.host}
        )
        headers: dict[str, str] = {}
        if self.push_token:
            raw = f"{self.username}:{self.push_token}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        resp = fetch("GET", url, headers)
        if resp.status != 200:
            raise RegistryError(f"token request for {self.name} returned HTTP {resp.status}")
        try:
            token = json.loads(resp.body).get("token")
        except ValueError as exc:
            raise RegistryError("token response is not JSON") from exc
        if not isinstance(token, str) or not token:
            raise RegistryError("token response carries no token")
        self._bearer = token
        return token

    def _auth(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}", **(dict(extra) if extra else {})}

    def list_tags(self) -> list[str]:
        tags: list[str] = []
        url: str | None = f"https://{self.host}/v2/{self.name}/tags/list?n=1000"
        while url:
            resp = fetch("GET", url, self._auth())
            if resp.status == 404:
                return []
            if resp.status != 200:
                raise RegistryError(f"tags/list returned HTTP {resp.status}")
            try:
                page = json.loads(resp.body).get("tags") or []
            except ValueError as exc:
                raise RegistryError("tags/list returned invalid JSON") from exc
            tags.extend(t for t in page if isinstance(t, str))
            url = _next_link(resp.headers.get("link"), self.host)
        return tags

    def get_manifest(self, ref: str) -> tuple[bytes, str, str] | None:
        """(raw bytes, media type, sha256 digest of the bytes) or None when absent."""
        quoted = urllib.parse.quote(ref, safe=":")
        url = f"https://{self.host}/v2/{self.name}/manifests/{quoted}"
        resp = fetch("GET", url, self._auth({"Accept": MANIFEST_ACCEPT}))
        if resp.status == 404:
            return None
        if resp.status != 200:
            raise RegistryError(f"GET manifest {ref} returned HTTP {resp.status}")
        digest = "sha256:" + hashlib.sha256(resp.body).hexdigest()
        served = resp.headers.get("docker-content-digest")
        if served is not None and served != digest:
            raise RegistryError(f"manifest {ref}: served digest {served} != content {digest}")
        media_type = resp.headers.get("content-type", "").split(";")[0].strip()
        if not media_type:
            try:
                media_type = str(json.loads(resp.body).get("mediaType", ""))
            except ValueError:
                media_type = ""
        if not media_type:
            raise RegistryError(f"manifest {ref} has no media type")
        return resp.body, media_type, digest

    def digest_of(self, ref: str) -> str | None:
        if ref not in self._digests:
            got = self.get_manifest(ref)
            self._digests[ref] = got[2] if got else None
        return self._digests[ref]

    def forget(self, ref: str) -> None:
        self._digests.pop(ref, None)

    def retag(self, digest: str, tag: str) -> None:
        """Point `tag` at `digest` by copying the exact manifest bytes (no rebuild)."""
        if not self.push_token:
            raise PromotionError("a registry write needs a push token (--token-env)")
        got = self.get_manifest(digest)
        if got is None:
            raise PromotionError(f"{digest} does not exist in {self.image}")
        body, media_type, actual = got
        if actual != digest:
            raise PromotionError(f"{digest} resolved to different content ({actual})")
        self.forget(tag)
        before = self.digest_of(tag)
        url = f"https://{self.host}/v2/{self.name}/manifests/{urllib.parse.quote(tag)}"
        resp = fetch("PUT", url, self._auth({"Content-Type": media_type}), body)
        if resp.status not in (200, 201):
            raise RegistryError(f"PUT {tag} returned HTTP {resp.status}")
        self.await_digest(tag, digest, stale=before)

    def await_digest(self, tag: str, digest: str, *, stale: str | None) -> None:
        """Read `tag` back until it resolves to `digest`, for a bounded time (#267).

        A read of ``None`` or of ``stale`` (what the tag held before our write) is the read
        path lagging, and is retried with exponential backoff. Any OTHER digest means someone
        else wrote the tag: that fails at once. Running out of attempts fails closed with the
        last digest observed — a write is never assumed to have landed.
        """
        delay = SETTLE_BASE_DELAY
        now: str | None = None
        for attempt in range(SETTLE_ATTEMPTS):
            self.forget(tag)
            now = self.digest_of(tag)
            if now == digest:
                return
            if now is not None and now != stale:
                raise PromotionError(
                    f"after writing, {tag} resolves to {now}, not {digest}: another write "
                    "replaced it"
                )
            if attempt + 1 < SETTLE_ATTEMPTS:
                sleep(delay)
                delay = min(delay * 2, SETTLE_MAX_DELAY)
        raise PromotionError(
            f"after writing, {tag} resolves to {now}, not {digest} "
            f"(still after {SETTLE_ATTEMPTS} reads)"
        )


def _next_link(link: str | None, host: str) -> str | None:
    if not link:
        return None
    match = re.search(r'<([^>]+)>;\s*rel="next"', link)
    if not match:
        return None
    target = match.group(1)
    return target if target.startswith("http") else f"https://{host}{target}"


def platform_digests(index: Mapping[str, Any]) -> dict[str, str]:
    """{os/arch[/variant]: digest} from an image index; attestation entries excluded."""
    out: dict[str, str] = {}
    for entry in index.get("manifests") or []:
        if not isinstance(entry, dict):
            continue
        annotations = entry.get("annotations") or {}
        if annotations.get("vnd.docker.reference.type") == "attestation-manifest":
            continue
        plat = entry.get("platform") or {}
        os_name, arch = plat.get("os"), plat.get("architecture")
        if not isinstance(os_name, str) or not isinstance(arch, str):
            continue
        if os_name == "unknown" and arch == "unknown":
            continue
        variant = plat.get("variant")
        label = f"{os_name}/{arch}" + (f"/{variant}" if isinstance(variant, str) else "")
        digest = entry.get("digest")
        if isinstance(digest, str) and DIGEST_RE.match(digest):
            out[label] = digest
    return out


# --------------------------------------------------------------------------------------
# Plan, publish, verify
# --------------------------------------------------------------------------------------


def _require_digest(digest: str) -> str:
    if not DIGEST_RE.match(digest):
        raise InputError(f"{digest!r} is not a sha256 digest")
    return digest


def plan(
    registry: Registry, version: str | None, digest: str | None, prerelease: bool
) -> dict[str, Any]:
    """Compute the promotion plan from registry state. Read-only.

    With ``version=None`` (realign) only the aliases over existing version tags are planned.
    """
    result: dict[str, Any] = {"image": registry.image, "version_tag": None, "aliases": []}
    if version is not None:
        if digest is None:
            raise InputError("a version needs the digest it promotes")
        current = registry.digest_of(version)
        if current is None:
            action = "create"
        elif current == digest:
            action = "noop"
        else:
            action = "conflict"
        result["version_tag"] = {
            "tag": version,
            "digest": digest,
            "current_digest": current,
            "action": action,
        }
    tags = registry.list_tags()
    stable = {t for t in tags if parse_stable(t) is not None}
    if version is not None and not prerelease:
        if parse_stable(version) is None:
            raise InputError(f"{version!r} is marked stable but is not MAJOR.MINOR.PATCH")
        stable.add(version)
    result["stable_versions"] = sorted(stable, key=lambda v: parse_stable(v) or (0, 0, 0))
    result["prerelease"] = prerelease
    if prerelease:
        return result  # a prerelease never moves an alias
    for alias, target in sorted(compute_aliases(stable).items()):
        target_digest = (
            digest if (version is not None and target == version) else registry.digest_of(target)
        )
        if target_digest is None:
            raise RegistryError(f"version tag {target} disappeared while planning")
        current = registry.digest_of(alias) if alias in tags else None
        if current == target_digest:
            action = "noop"
        elif current is None:
            action = "create"
        else:
            action = "move"
        result["aliases"].append(
            {
                "alias": alias,
                "target_version": target,
                "target_digest": target_digest,
                "current_digest": current,
                "action": action,
            }
        )
    return result


def _conflict_message(vt: Mapping[str, Any]) -> str:
    return (
        f"version tag {vt['tag']} already points at {vt['current_digest']}, not "
        f"{vt['digest']}. A published version is never replaced; release a new version."
    )


def publish(registry: Registry, version: str, digest: str, prerelease: bool) -> dict[str, Any]:
    """Write the version tag (once), then converge the aliases. Returns the applied plan."""
    _require_digest(digest)
    first = plan(registry, version, digest, prerelease)
    vt = first["version_tag"]
    if vt["action"] == "conflict":
        raise PromotionError(_conflict_message(vt))
    if vt["action"] == "create":
        registry.retag(digest, version)
    # Re-plan after the version write: another promotion may have landed meanwhile, and the
    # aliases must reflect what is actually published now. Confirm the version tag through
    # the bounded read-back first, so a lagging read is not mistaken for a lost write (#267).
    registry.await_digest(version, digest, stale=None)
    final = plan(registry, version, digest, prerelease)
    if final["version_tag"]["action"] != "noop":
        raise PromotionError(f"version tag {version} did not settle on {digest}")
    final["version_tag"]["action"] = vt["action"]
    final["version_tag"]["current_digest"] = vt["current_digest"]
    for entry in final["aliases"]:
        if entry["action"] != "noop":
            registry.retag(entry["target_digest"], entry["alias"])
    return final


def realign(registry: Registry, apply: bool) -> dict[str, Any]:
    result = plan(registry, None, None, prerelease=False)
    if apply:
        for entry in result["aliases"]:
            if entry["action"] != "noop":
                registry.retag(entry["target_digest"], entry["alias"])
    result["applied"] = apply
    return result


def verify(registry: Registry, digest: str, tags: Sequence[str]) -> list[str]:
    _require_digest(digest)
    problems: list[str] = []
    for tag in tags:
        # The tags were just written, so a mismatch may be the read path lagging (#267):
        # re-read for a bounded time before reporting it.
        delay = SETTLE_BASE_DELAY
        got: str | None = None
        for attempt in range(SETTLE_ATTEMPTS):
            registry.forget(tag)
            got = registry.digest_of(tag)
            if got == digest:
                break
            if attempt + 1 < SETTLE_ATTEMPTS:
                sleep(delay)
                delay = min(delay * 2, SETTLE_MAX_DELAY)
        if got != digest:
            problems.append(f"{registry.image}:{tag} resolves to {got}, expected {digest}")
    return problems


# --------------------------------------------------------------------------------------
# Known-good (operator)
# --------------------------------------------------------------------------------------


def _github_json(url: str) -> Any:
    resp = fetch("GET", url, {"Accept": "application/vnd.github+json"})
    if resp.status != 200:
        raise RegistryError(f"GET {url} returned HTTP {resp.status}")
    try:
        return json.loads(resp.body)
    except ValueError as exc:
        raise RegistryError(f"GET {url} returned invalid JSON") from exc


def known_good(registry: Registry, releases_repo: str) -> dict[str, Any]:
    """Promoted versions (with release records) vs the registry, newest first."""
    releases = _github_json(f"{GITHUB_API}/repos/{releases_repo}/releases?per_page=100")
    recorded: dict[str, dict[str, Any]] = {}
    for rel in releases if isinstance(releases, list) else []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        asset = next(
            (
                a
                for a in rel.get("assets") or []
                if isinstance(a, dict) and a.get("name") == RECORD_ASSET
            ),
            None,
        )
        if asset is None:
            continue
        record = _github_json(str(asset.get("browser_download_url")))
        version = record.get("version") if isinstance(record, dict) else None
        digest = record.get("digest") if isinstance(record, dict) else None
        if isinstance(version, str) and isinstance(digest, str) and parse_stable(version):
            recorded[version] = record
    tags = registry.list_tags()
    stable = sorted(
        (t for t in tags if parse_stable(t) is not None),
        key=lambda v: parse_stable(v) or (0, 0, 0),
        reverse=True,
    )
    latest = registry.digest_of("latest") if "latest" in tags else None
    rows: list[dict[str, Any]] = []
    for version in stable:
        digest = registry.digest_of(version)
        record = recorded.get(version)
        if record is None:
            status = "legacy-unverified"
        elif record.get("digest") == digest:
            status = "promoted"
        else:
            status = "record-mismatch"
        rows.append(
            {
                "version": version,
                "digest": digest,
                "status": status,
                "is_latest": digest is not None and digest == latest,
            }
        )
    current = next((r for r in rows if r["is_latest"]), None)
    previous = None
    if current is not None:
        cur_key = parse_stable(current["version"]) or (0, 0, 0)
        previous = next(
            (
                r
                for r in rows
                if r["status"] == "promoted" and (parse_stable(r["version"]) or (0, 0, 0)) < cur_key
            ),
            None,
        )
    return {
        "image": registry.image,
        "latest_digest": latest,
        "current": current,
        "previous_known_good": previous,
        "versions": rows,
    }


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _emit(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def _write_github_output(path: str | None, values: Mapping[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            text = json.dumps(value) if not isinstance(value, str) else value
            if isinstance(value, bool):
                text = "true" if value else "false"
            fh.write(f"{key}={text}\n")


def _push_token(env_name: str | None) -> str:
    if not env_name:
        raise InputError("--token-env is required for a registry write")
    token = os.environ.get(env_name, "")
    if not token:
        raise InputError(f"environment variable {env_name} is empty; refusing to write anonymously")
    return token


def _cmd_classify(args: argparse.Namespace) -> int:
    info = classify(args.tag)
    _emit(info.as_dict())
    _write_github_output(args.github_output, info.as_dict())
    return 0


def _cmd_check_versions(args: argparse.Namespace) -> int:
    problems = check_versions(args.version, Path(args.pyproject), Path(args.package_json))
    for problem in problems:
        print(f"version mismatch: {problem}", file=sys.stderr)
    if not problems:
        print(f"versions consistent: {args.version}")
    return 1 if problems else 0


def _cmd_normalize(args: argparse.Namespace) -> int:
    print(normalize(args.version))
    return 0


def _cmd_index(args: argparse.Namespace) -> int:
    registry = Registry.for_repo(args.repo)
    got = registry.get_manifest(_require_digest(args.digest))
    if got is None:
        raise PromotionError(f"{args.digest} not found in {registry.image}")
    digests = platform_digests(json.loads(got[0]))
    _emit(digests)
    if args.expect_platforms is not None:
        want = sorted(p for p in args.expect_platforms.split(",") if p)
        if sorted(digests) != want:
            raise PromotionError(
                f"{args.digest} carries platforms {sorted(digests)}, expected {want}"
            )
    _write_github_output(
        args.github_output, {"platform_digests": json.dumps(digests, sort_keys=True)}
    )
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    registry = Registry.for_repo(args.repo)
    result = plan(registry, args.version, _require_digest(args.digest), args.prerelease)
    _emit(result)
    if result["version_tag"]["action"] == "conflict":
        print(_conflict_message(result["version_tag"]), file=sys.stderr)
        return 1
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    registry = Registry.for_repo(args.repo, push_token=_push_token(args.token_env))
    result = publish(registry, args.version, args.digest, args.prerelease)
    _emit(result)
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    registry = Registry.for_repo(args.repo)
    tags = [t for t in args.tags.split(",") if t]
    problems = verify(registry, args.digest, tags)
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"verified: {', '.join(tags)} -> {args.digest}")
    return 1 if problems else 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    digest = Registry.for_repo(args.repo).digest_of(args.tag)
    print(digest or "")
    return 0


def _cmd_known_good(args: argparse.Namespace) -> int:
    registry = Registry.for_repo(args.repo)
    host_name = split_repo(args.repo)[1]
    _emit(known_good(registry, args.releases_repo or host_name))
    return 0


def _cmd_realign(args: argparse.Namespace) -> int:
    token = _push_token(args.token_env) if args.apply else None
    registry = Registry.for_repo(args.repo, push_token=token)
    _emit(realign(registry, args.apply))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("classify", help="validate a release tag")
    p.add_argument("--tag", required=True)
    p.add_argument("--github-output")
    p.set_defaults(func=_cmd_classify)

    p = sub.add_parser("check-versions", help="tag vs backend/frontend package versions")
    p.add_argument("--version", required=True)
    p.add_argument("--pyproject", default="backend/pyproject.toml")
    p.add_argument("--package-json", default="frontend/package.json")
    p.set_defaults(func=_cmd_check_versions)

    p = sub.add_parser("normalize", help="PEP 440 form of a version")
    p.add_argument("--version", required=True)
    p.set_defaults(func=_cmd_normalize)

    p = sub.add_parser("index", help="per-platform digests of an image index")
    p.add_argument("--repo", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument(
        "--expect-platforms", help="comma-separated; refuse unless the index carries exactly these"
    )
    p.add_argument("--github-output")
    p.set_defaults(func=_cmd_index)

    for name, func, helptext in (
        ("plan", _cmd_plan, "read-only promotion plan"),
        ("publish", _cmd_publish, "write the version tag and converge aliases"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--repo", required=True)
        p.add_argument("--version", required=True)
        p.add_argument("--digest", required=True)
        p.add_argument("--prerelease", action="store_true")
        if name == "publish":
            p.add_argument("--token-env", required=True)
            p.add_argument("--out")
        p.set_defaults(func=func)

    p = sub.add_parser("verify", help="tags must resolve to a digest")
    p.add_argument("--repo", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--tags", required=True, help="comma-separated")
    p.set_defaults(func=_cmd_verify)

    p = sub.add_parser("resolve", help="digest a tag points at (empty when absent)")
    p.add_argument("--repo", required=True)
    p.add_argument("--tag", required=True)
    p.set_defaults(func=_cmd_resolve)

    p = sub.add_parser("known-good", help="promoted versions and the previous known-good digest")
    p.add_argument("--repo", default="ghcr.io/get2knowio/hangar")
    p.add_argument("--releases-repo", help="owner/name on GitHub (default: the image name)")
    p.set_defaults(func=_cmd_known_good)

    p = sub.add_parser("realign", help="converge aliases over existing version tags")
    p.add_argument("--repo", default="ghcr.io/get2knowio/hangar")
    p.add_argument("--apply", action="store_true", help="write (default: dry run)")
    p.add_argument("--token-env", help="env var holding a write:packages token (with --apply)")
    p.set_defaults(func=_cmd_realign)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except PromotionError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except RegistryError as exc:
        print(f"registry error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
