"""Tests for ``scripts/release/promotion.py`` (spec 005: the promotion rule, #202).

The script is release tooling loaded by path. The registry is a fake served through the
module's ``fetch`` seam, so nothing here touches the network.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "release" / "promotion.py"
INDEX = "application/vnd.oci.image.index.v1+json"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hangar_release_promotion", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


promo = _load()


def _index(label: str) -> bytes:
    """A distinct, deterministic image index per label."""
    doc = {
        "schemaVersion": 2,
        "mediaType": INDEX,
        "manifests": [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": "sha256:" + hashlib.sha256(f"{label}-amd64".encode()).hexdigest(),
                "size": 1,
                "platform": {"os": "linux", "architecture": "amd64"},
            },
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": "sha256:" + hashlib.sha256(f"{label}-arm64".encode()).hexdigest(),
                "size": 1,
                "platform": {"os": "linux", "architecture": "arm64"},
            },
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": "sha256:" + hashlib.sha256(f"{label}-att".encode()).hexdigest(),
                "size": 1,
                "platform": {"os": "unknown", "architecture": "unknown"},
                "annotations": {"vnd.docker.reference.type": "attestation-manifest"},
            },
        ],
    }
    return json.dumps(doc, sort_keys=True).encode()


def _digest(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


class FakeRegistry:
    """In-memory OCI registry behind the ``fetch`` seam."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}  # digest -> manifest bytes
        self.tags: dict[str, str] = {}  # tag -> digest
        self.puts: list[tuple[str, str]] = []  # (tag, digest)
        self.token_auth: list[str | None] = []
        self.page_size = 1000
        # #267: after a PUT, this many reads of that tag still see what it held before (None
        # for a new tag), as GHCR's read path did while publishing 0.4.0.
        self.lag_after_put = 0
        self.stale_reads: dict[str, list[str | None]] = {}

    def add(self, label: str, *tags: str) -> str:
        body = _index(label)
        digest = _digest(body)
        self.blobs[digest] = body
        for tag in tags:
            self.tags[tag] = digest
        return digest

    def fetch(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> Any:
        headers = headers or {}
        parts = urlsplit(url)
        if parts.path == "/token":
            self.token_auth.append(headers.get("Authorization"))
            scope = parse_qs(parts.query)["scope"][0]
            token = "push-token" if scope.endswith(",push") else "pull-token"
            return promo.Response(200, {}, json.dumps({"token": token}).encode())
        bearer = headers.get("Authorization", "")
        if not bearer.startswith("Bearer "):
            return promo.Response(401, {}, b"")
        if parts.path.endswith("/tags/list"):
            names = sorted(self.tags)
            start = int(parse_qs(parts.query).get("last", ["-1"])[0]) + 1
            page = names[start : start + self.page_size]
            hdrs: dict[str, str] = {}
            if start + self.page_size < len(names):
                last = start + self.page_size - 1
                hdrs["link"] = f'</v2/acme/hangar/tags/list?n=1000&last={last}>; rel="next"'
            return promo.Response(200, hdrs, json.dumps({"tags": page}).encode())
        ref = unquote(parts.path.rsplit("/manifests/", 1)[1])
        if method == "GET":
            if self.stale_reads.get(ref):
                digest = self.stale_reads[ref].pop(0)
            else:
                digest = ref if ref.startswith("sha256:") else self.tags.get(ref)
            if digest is None or digest not in self.blobs:
                return promo.Response(404, {}, b"")
            return promo.Response(
                200,
                {"content-type": INDEX, "docker-content-digest": digest},
                self.blobs[digest],
            )
        if method == "PUT":
            if bearer != "Bearer push-token":
                return promo.Response(403, {}, b"")
            assert body is not None
            assert headers.get("Content-Type") == INDEX
            digest = _digest(body)
            self.blobs.setdefault(digest, body)
            if self.lag_after_put:
                self.stale_reads[ref] = [self.tags.get(ref)] * self.lag_after_put
            self.tags[ref] = digest
            self.puts.append((ref, digest))
            return promo.Response(201, {"docker-content-digest": digest}, b"")
        raise AssertionError(f"unexpected {method} {url}")


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    fake = FakeRegistry()
    monkeypatch.setattr(promo, "fetch", fake.fetch)
    return fake


@pytest.fixture(autouse=True)
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the read-back backoff instead of waiting it out (#267)."""
    slept: list[float] = []
    monkeypatch.setattr(promo, "sleep", slept.append)
    return slept


def _client(push: bool = False) -> Any:
    return promo.Registry.for_repo("ghcr.io/acme/hangar", push_token="tok" if push else None)


def _aliases(fake: FakeRegistry) -> dict[str, str]:
    by_digest = {d: t for t, d in fake.tags.items() if promo.parse_stable(t)}
    return {a: by_digest.get(fake.tags[a], "?") for a in fake.tags if not promo.parse_stable(a)}


# --- classify / normalize / versions --------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "version", "pre"),
    [
        ("v0.3.12", "0.3.12", False),
        ("v1.0.0", "1.0.0", False),
        ("v0.4.0-rc.1", "0.4.0-rc.1", True),
        ("v0.4.0rc1", "0.4.0rc1", True),
        ("v2.1.0-beta.2", "2.1.0-beta.2", True),
        ("v2.1.0a1", "2.1.0a1", True),
        ("v2.1.0.dev3", "2.1.0.dev3", True),
    ],
)
def test_classify_accepts_release_and_prerelease_tags(tag: str, version: str, pre: bool) -> None:
    info = promo.classify(tag)
    assert (info.version, info.prerelease) == (version, pre)


@pytest.mark.parametrize(
    "tag", ["0.3.12", "v1.2", "v1.2.3.4", "release-1", "v01.2.3", "v1.2.3+build.5", "v1.2.3 ", ""]
)
def test_classify_refuses_non_version_tags(tag: str) -> None:
    with pytest.raises(promo.InputError):
        promo.classify(tag)


def test_classify_cli_writes_github_output(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert promo.main(["classify", "--tag", "v0.4.0-rc.1", "--github-output", str(out)]) == 0
    lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert lines["version"] == "0.4.0-rc.1"
    assert lines["prerelease"] == "true"
    assert promo.main(["classify", "--tag", "v1.2"]) == 2


@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("0.3.11", "0.3.11"),
        ("0.4.0-rc.1", "0.4.0rc1"),
        ("0.4.0rc1", "0.4.0rc1"),
        ("1.0.0-beta.2", "1.0.0b2"),
        ("1.0.0-alpha.1", "1.0.0a1"),
        ("1.0.0.dev4", "1.0.0.dev4"),
        ("1.0.0-dev.4", "1.0.0.dev4"),
        ("1.0.0-foo", "1.0.0-foo"),
    ],
)
def test_normalize(raw: str, normal: str) -> None:
    assert promo.normalize(raw) == normal


def _write_versions(tmp_path: Path, backend: str | None, frontend: str) -> tuple[Path, Path]:
    pyproject = tmp_path / "pyproject.toml"
    if backend is None:
        pyproject.write_text('[project]\nname = "hangar"\ndynamic = ["version"]\n')
    else:
        pyproject.write_text(f'[project]\nname = "hangar"\nversion = "{backend}"\n')
    package = tmp_path / "package.json"
    package.write_text(json.dumps({"name": "hangar-frontend", "version": frontend}))
    return pyproject, package


def test_check_versions_consistent_static_and_prerelease(tmp_path: Path) -> None:
    py, pkg = _write_versions(tmp_path, "0.4.0rc1", "0.4.0-rc.1")
    assert promo.check_versions("0.4.0-rc.1", py, pkg) == []


def test_check_versions_reports_each_mismatch(tmp_path: Path) -> None:
    py, pkg = _write_versions(tmp_path, "0.3.11", "0.3.10")
    problems = promo.check_versions("0.3.12", py, pkg)
    assert len(problems) == 2
    assert "backend" in problems[0] and "frontend" in problems[1]


def test_check_versions_skips_dynamic_backend_version(tmp_path: Path) -> None:
    """Under hatch-vcs (PR #152) the backend version is derived from the tag itself."""
    py, pkg = _write_versions(tmp_path, None, "0.3.12")
    assert promo.check_versions("0.3.12", py, pkg) == []


def test_check_versions_against_the_repository() -> None:
    """The committed backend and frontend versions agree with each other."""
    py = REPO_ROOT / "backend" / "pyproject.toml"
    pkg = REPO_ROOT / "frontend" / "package.json"
    version = json.loads(pkg.read_text())["version"]
    assert promo.check_versions(version, py, pkg) == []


# --- the alias rule -------------------------------------------------------------------


def test_compute_aliases_highest_per_line() -> None:
    got = promo.compute_aliases(["0.3.6", "0.3.11", "0.3.9", "0.4.0", "1.0.0", "0.10.2"])
    assert got == {
        "latest": "1.0.0",
        "0": "0.10.2",
        "1": "1.0.0",
        "0.3": "0.3.11",
        "0.4": "0.4.0",
        "0.10": "0.10.2",
        "1.0": "1.0.0",
    }


def test_compute_aliases_ignores_prereleases_and_junk() -> None:
    got = promo.compute_aliases(["0.3.11", "0.4.0-rc.1", "0.4.0rc1", "latest", "candidate-x"])
    assert got == {"latest": "0.3.11", "0": "0.3.11", "0.3": "0.3.11"}


def test_platform_digests_excludes_attestations() -> None:
    got = promo.platform_digests(json.loads(_index("x")))
    assert set(got) == {"linux/amd64", "linux/arm64"}


# --- plan / publish (fake registry) ---------------------------------------------------


def _promote(fake: FakeRegistry, version: str, label: str, prerelease: bool = False) -> Any:
    body = _index(label)
    digest = _digest(body)
    fake.blobs[digest] = body  # the candidate exists by digest only
    return promo.publish(_client(push=True), version, digest, prerelease)


def test_issue_202_burst_in_any_order_ends_on_the_highest(reg: FakeRegistry) -> None:
    """v0.3.7..v0.3.11 published within seconds: finish order must not decide the aliases."""
    for v in ["0.3.9", "0.3.11", "0.3.7", "0.3.10", "0.3.8"]:
        _promote(reg, v, f"build-{v}")
    assert _aliases(reg) == {"latest": "0.3.11", "0": "0.3.11", "0.3": "0.3.11"}


def test_older_patch_after_new_minor_moves_only_its_line(reg: FakeRegistry) -> None:
    _promote(reg, "0.3.11", "b311")
    _promote(reg, "0.4.0", "b400")
    _promote(reg, "0.3.12", "b312")
    assert _aliases(reg) == {"latest": "0.4.0", "0": "0.4.0", "0.3": "0.3.12", "0.4": "0.4.0"}


def test_new_major_keeps_old_major_alias(reg: FakeRegistry) -> None:
    _promote(reg, "0.9.0", "b090")
    _promote(reg, "1.0.0", "b100")
    assert _aliases(reg)["latest"] == "1.0.0"
    assert _aliases(reg)["0"] == "0.9.0"
    assert _aliases(reg)["1"] == "1.0.0"


def test_prerelease_writes_only_its_version_tag(reg: FakeRegistry) -> None:
    _promote(reg, "0.3.11", "b311")
    before = dict(reg.tags)
    result = _promote(reg, "0.4.0-rc.1", "rc1", prerelease=True)
    assert result["aliases"] == []
    assert set(reg.tags) - set(before) == {"0.4.0-rc.1"}
    assert {k: v for k, v in reg.tags.items() if k in before} == before


def test_legacy_stale_aliases_heal_on_next_promotion(reg: FakeRegistry) -> None:
    """Today's registry: latest/0/0.3 stuck on 0.3.6. Promoting 0.4.0 also fixes 0.3."""
    for v in ["0.3.6", "0.3.11"]:
        reg.add(f"legacy-{v}", v)
    reg.tags["latest"] = reg.tags["0"] = reg.tags["0.3"] = reg.tags["0.3.6"]
    _promote(reg, "0.4.0", "b400")
    assert _aliases(reg) == {"latest": "0.4.0", "0": "0.4.0", "0.3": "0.3.11", "0.4": "0.4.0"}


def test_retry_with_same_digest_is_a_noop(reg: FakeRegistry) -> None:
    _promote(reg, "0.3.12", "b312")
    writes = len(reg.puts)
    result = _promote(reg, "0.3.12", "b312")
    assert result["version_tag"]["action"] == "noop"
    assert len(reg.puts) == writes


def test_rebuild_cannot_replace_a_published_version(reg: FakeRegistry) -> None:
    _promote(reg, "0.3.12", "b312")
    snapshot = dict(reg.tags)
    with pytest.raises(promo.PromotionError, match="never replaced"):
        _promote(reg, "0.3.12", "b312-rebuilt")
    assert reg.tags == snapshot


def test_plan_cli_exits_1_on_conflict(reg: FakeRegistry) -> None:
    reg.add("old", "0.3.12")
    other = reg.add("new")
    code = promo.main(
        ["plan", "--repo", "ghcr.io/acme/hangar", "--version", "0.3.12", "--digest", other]
    )
    assert code == 1


def test_plan_is_read_only_and_anonymous(reg: FakeRegistry) -> None:
    reg.add("a", "0.3.11", "latest")
    digest = reg.add("b")
    result = promo.plan(_client(), "0.3.12", digest, prerelease=False)
    assert result["version_tag"]["action"] == "create"
    assert {a["alias"]: a["action"] for a in result["aliases"]} == {
        "latest": "move",
        "0": "create",
        "0.3": "create",
    }
    assert reg.puts == []
    assert all(auth is None for auth in reg.token_auth)


def test_retag_copies_exact_bytes(reg: FakeRegistry) -> None:
    digest = reg.add("x")
    client = _client(push=True)
    client.retag(digest, "0.5.0")
    assert reg.tags["0.5.0"] == digest
    assert reg.puts == [("0.5.0", digest)]
    assert reg.token_auth[-1] is not None and reg.token_auth[-1].startswith("Basic ")
    user, _, secret = base64.b64decode(reg.token_auth[-1].split()[1]).decode().partition(":")
    assert secret == "tok" and user


def test_write_without_token_refuses(reg: FakeRegistry) -> None:
    digest = reg.add("x")
    with pytest.raises(promo.PromotionError):
        _client().retag(digest, "0.5.0")
    assert reg.puts == []


def test_publish_cli_refuses_empty_token_env(
    reg: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = reg.add("x")
    monkeypatch.delenv("EMPTY_TOKEN", raising=False)
    code = promo.main(
        [
            "publish",
            "--repo",
            "ghcr.io/acme/hangar",
            "--version",
            "0.5.0",
            "--digest",
            digest,
            "--token-env",
            "EMPTY_TOKEN",
        ]
    )
    assert code == 2
    assert reg.puts == []


def test_tag_listing_follows_pagination(reg: FakeRegistry) -> None:
    for i in range(5):
        reg.add(f"v{i}", f"0.1.{i}")
    reg.page_size = 2
    assert sorted(_client().list_tags()) == [f"0.1.{i}" for i in range(5)]


def test_verify_reports_mismatch(reg: FakeRegistry) -> None:
    a = reg.add("a", "0.3.12", "latest")
    reg.add("b", "0.3")
    assert promo.verify(_client(), a, ["0.3.12", "latest"]) == []
    problems = promo.verify(_client(), a, ["0.3"])
    assert len(problems) == 1 and "0.3" in problems[0]


def test_realign_dry_run_writes_nothing(reg: FakeRegistry) -> None:
    reg.add("l36", "0.3.6")
    reg.add("l311", "0.3.11")
    reg.tags["latest"] = reg.tags["0.3.6"]
    result = promo.realign(_client(), apply=False)
    assert {a["alias"]: a["action"] for a in result["aliases"]}["latest"] == "move"
    assert reg.puts == []
    promo.realign(_client(push=True), apply=True)
    assert _aliases(reg)["latest"] == "0.3.11"


def test_served_digest_mismatch_is_an_error(
    reg: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg.add("a", "0.3.12")

    def lying(method: str, url: str, headers: Any = None, body: Any = None) -> Any:
        resp = reg.fetch(method, url, headers, body)
        if "/manifests/" in url and resp.status == 200:
            return promo.Response(
                200, {**resp.headers, "docker-content-digest": "sha256:" + "0" * 64}, resp.body
            )
        return resp

    monkeypatch.setattr(promo, "fetch", lying)
    with pytest.raises(promo.RegistryError):
        _client().digest_of("0.3.12")


# --- known-good -----------------------------------------------------------------------


def test_known_good_identifies_previous_promoted_digest(
    reg: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = reg.add("l311", "0.3.11")
    d312 = reg.add("b312", "0.3.12")
    d313 = reg.add("b313", "0.3.13", "latest", "0", "0.3")
    records = {
        "0.3.12": {"version": "0.3.12", "digest": d312},
        "0.3.13": {"version": "0.3.13", "digest": d313},
    }
    releases = [
        {
            "tag_name": f"v{v}",
            "draft": False,
            "prerelease": False,
            "assets": [{"name": "release-record.json", "browser_download_url": f"https://x/{v}"}],
        }
        for v in records
    ] + [{"tag_name": "v0.3.11", "draft": False, "prerelease": False, "assets": []}]

    def fetch(method: str, url: str, headers: Any = None, body: Any = None) -> Any:
        if url.startswith(promo.GITHUB_API):
            return promo.Response(200, {}, json.dumps(releases).encode())
        if url.startswith("https://x/"):
            return promo.Response(200, {}, json.dumps(records[url.rsplit("/", 1)[1]]).encode())
        return reg.fetch(method, url, headers, body)

    monkeypatch.setattr(promo, "fetch", fetch)
    result = promo.known_good(_client(), "acme/hangar")
    assert result["current"]["version"] == "0.3.13"
    assert result["previous_known_good"]["version"] == "0.3.12"
    assert result["previous_known_good"]["digest"] == d312
    statuses = {r["version"]: r["status"] for r in result["versions"]}
    assert statuses == {
        "0.3.13": "promoted",
        "0.3.12": "promoted",
        "0.3.11": "legacy-unverified",
    }
    assert legacy not in {d312, d313}


def test_index_cli_refuses_a_missing_claimed_platform(reg: FakeRegistry, tmp_path: Path) -> None:
    digest = reg.add("cand")
    out = tmp_path / "out"
    base = ["index", "--repo", "ghcr.io/acme/hangar", "--digest", digest]
    ok = promo.main(
        [*base, "--expect-platforms", "linux/arm64,linux/amd64", "--github-output", str(out)]
    )
    assert ok == 0
    assert "platform_digests=" in out.read_text()
    missing = promo.main([*base, "--expect-platforms", "linux/amd64,linux/arm64,linux/riscv64"])
    assert missing == 1
    extra = promo.main([*base, "--expect-platforms", "linux/amd64"])
    assert extra == 1


def test_resolve_cli_prints_digest_or_nothing(
    reg: FakeRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    digest = reg.add("a", "latest")
    assert promo.main(["resolve", "--repo", "ghcr.io/acme/hangar", "--tag", "latest"]) == 0
    assert capsys.readouterr().out.strip() == digest
    assert promo.main(["resolve", "--repo", "ghcr.io/acme/hangar", "--tag", "0.9.9"]) == 0
    assert capsys.readouterr().out.strip() == ""


# --- read-after-write lag (#267) ----------------------------------------------------------


def test_retag_waits_out_a_lagging_read_of_a_new_tag(
    reg: FakeRegistry, sleeps: list[float]
) -> None:
    digest = reg.add("x")
    reg.lag_after_put = 3  # three reads still 404 after the PUT
    _client(push=True).retag(digest, "0.5.0")
    assert reg.tags["0.5.0"] == digest
    assert sleeps == [1.0, 2.0, 4.0]


def test_retag_waits_out_a_lagging_read_of_a_moved_tag(
    reg: FakeRegistry, sleeps: list[float]
) -> None:
    reg.add("old", "0.3")
    new = reg.add("new")
    reg.lag_after_put = 2  # two reads still see the old digest
    _client(push=True).retag(new, "0.3")
    assert reg.tags["0.3"] == new
    assert sleeps == [1.0, 2.0]


def test_retag_fails_closed_when_the_tag_never_settles(
    reg: FakeRegistry, sleeps: list[float]
) -> None:
    digest = reg.add("x")
    reg.lag_after_put = promo.SETTLE_ATTEMPTS + 2
    with pytest.raises(promo.PromotionError, match=r"still after 6 reads"):
        _client(push=True).retag(digest, "0.5.0")
    assert len(sleeps) == promo.SETTLE_ATTEMPTS - 1
    assert max(sleeps) <= promo.SETTLE_MAX_DELAY
    assert sum(sleeps) == 1.0 + 2.0 + 4.0 + 8.0 + 16.0  # bounded: ~31 s


def test_retag_fails_at_once_when_another_write_replaced_the_tag(
    reg: FakeRegistry, sleeps: list[float]
) -> None:
    digest = reg.add("x")
    foreign = reg.add("someone-else")
    reg.stale_reads["0.5.0"] = []
    client = _client(push=True)
    real_fetch = reg.fetch

    def racing_fetch(method: str, url: str, headers: Any = None, body: Any = None) -> Any:
        resp = real_fetch(method, url, headers, body)
        if method == "PUT":
            reg.tags["0.5.0"] = foreign  # a concurrent writer lands right after ours
        return resp

    promo.fetch = racing_fetch
    try:
        with pytest.raises(promo.PromotionError, match="another write replaced it"):
            client.retag(digest, "0.5.0")
    finally:
        promo.fetch = real_fetch
    assert sleeps == []


def test_publish_converges_in_one_run_despite_read_lag(
    reg: FakeRegistry, sleeps: list[float]
) -> None:
    """The 0.4.0 publish needed three reruns; with the bounded read-back it needs none."""
    _promote(reg, "0.3.11", "b311")
    reg.lag_after_put = 2
    result = _promote(reg, "0.4.0", "b400")
    assert result["version_tag"]["action"] == "create"
    assert _aliases(reg) == {"latest": "0.4.0", "0": "0.4.0", "0.3": "0.3.11", "0.4": "0.4.0"}
    assert sleeps  # it did have to wait


def test_verify_retries_a_lagging_read_then_passes(reg: FakeRegistry, sleeps: list[float]) -> None:
    a = reg.add("a", "0.4.0")
    reg.stale_reads["0.4.0"] = [None, None]
    assert promo.verify(_client(), a, ["0.4.0"]) == []
    assert sleeps == [1.0, 2.0]


def test_verify_still_reports_a_persistent_mismatch(reg: FakeRegistry, sleeps: list[float]) -> None:
    a = reg.add("a", "0.4.0")
    reg.add("b", "0.4")
    problems = promo.verify(_client(), a, ["0.4"])
    assert len(problems) == 1 and "0.4" in problems[0]
    assert len(sleeps) == promo.SETTLE_ATTEMPTS - 1
