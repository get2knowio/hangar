"""Tests for ``scripts/release_ledger.py`` (spec 002, release qualification ledger).

The script is loaded by path (it is release tooling, not part of the ``hangar``
package). Nothing here touches the network: ``compare`` is exercised with a
monkeypatched ``fetch``.
"""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import re
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "release_ledger.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_ledger", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_ledger"] = module
    spec.loader.exec_module(module)
    return module


rl = _load_module()

SHA_A = "a" * 40
SHA_B = "b" * 40
D_VERSION = "sha256:" + "1" * 64
D_OTHER = "sha256:" + "2" * 64
D_AMD64 = "sha256:" + "3" * 64
D_ARM64 = "sha256:" + "4" * 64

Doc = dict[str, Any]


def _claim(cid: str, **over: Any) -> Doc:
    claim: Doc = {
        "id": cid,
        "title": f"{cid} title",
        "claim": f"{cid} promise",
        "source": "spec 001",
        "journey": "An operator does the thing.",
        "owner": "@owner",
        "role": "product",
        "implementation": ["backend/src/hangar/main.py"],
        "tests": [],
        "missing_proof": "A packaged run is needed.",
        "status": "unverified",
        "follow_up": ["spec 04"],
    }
    claim.update(over)
    return claim


def minimal_valid_ledger() -> Doc:
    """A ledger that passes every rule; each negative test mutates a copy."""
    claims = [_claim(f"SC-{n:03d}") for n in range(1, 11)]
    claims.append(
        _claim(
            "REL-CANDIDATE",
            role="release",
            status="verified",
            revision=SHA_A,
            missing_proof="",
            follow_up=[],
            tests=[{"path": "backend/tests/x.py", "names": ["t"], "class": "mocked"}],
            evidence=[
                {
                    "date": dt.date(2026, 12, 15),
                    "class": "inspection",
                    "environment": "public registry metadata",
                    "steps": "python scripts/release_ledger.py compare",
                    "expected": "candidate recorded",
                    "observed": "candidate recorded",
                    "revision": SHA_A,
                }
            ],
        )
    )
    return {
        "schema_version": 1,
        "updated": dt.date(2026, 12, 15),
        "candidate": {
            "id": "cand-2026-12-15",
            "observed": dt.date(2026, 12, 15),
            "release_tag": "v1.0.0",
            "release_commit": SHA_A,
            "main_commit": SHA_B,
            "commits_ahead": 3,
            "candidate_revision": SHA_B,
            "tags": [
                {
                    "tag": "latest",
                    "digest": D_VERSION,
                    "platforms": ["linux/amd64", "linux/arm64"],
                    "matches_release": True,
                    "platform_digests": {"linux/amd64": D_AMD64, "linux/arm64": D_ARM64},
                },
                {
                    "tag": "1",
                    "digest": D_OTHER,
                    "platforms": ["linux/amd64"],
                    "matches_release": False,
                    "platform_digests": {"linux/amd64": D_AMD64},
                },
                {
                    "tag": "1.0.0",
                    "digest": D_VERSION,
                    "platforms": ["linux/amd64", "linux/arm64"],
                    "matches_release": True,
                    "platform_digests": {"linux/amd64": D_AMD64, "linux/arm64": D_ARM64},
                },
            ],
        },
        "claim": claims,
        "matrix": [
            {
                "path": "github-app",
                "provider_version": "untested",
                "permission": "read-only",
                "access_mode": "forward-auth",
                "database": "sqlite",
                "arch": "amd64",
                "classification": "experimental",
                "claims": ["SC-001"],
                "loses": "Nothing has been run against a real provider.",
            }
        ],
        "decision": [
            {
                "id": "DEC-2026-12-15",
                "date": dt.date(2026, 12, 15),
                "owner": "@owner",
                "status": "adopted",
                "ledger_revision": "cand-2026-12-15",
                "basis": "readiness review",
                "ratification": "merge of the PR",
                "included": ["self-hosted compose"],
                "excluded": [
                    {
                        "capability": "Gitea",
                        "classification": "experimental",
                        "loses": "No real-provider run.",
                    }
                ],
                "gating": ["REL-CANDIDATE"],
                "rule": "Announcement is blocked while any gating claim is not verified.",
            }
        ],
        "pending": [
            {
                "ref": "#152",
                "title": "adopt standard",
                "state": "open",
                "observed": dt.date(2026, 12, 15),
                "affects": ["REL-CANDIDATE"],
                "requalify": "Re-run on merge.",
            }
        ],
    }


def _claim_of(doc: Doc, cid: str) -> Doc:
    return next(c for c in doc["claim"] if c["id"] == cid)


def codes(findings: list[Any]) -> set[str]:
    return {f.code for f in findings}


# --- positive baseline ----------------------------------------------------------------------


def test_minimal_ledger_passes() -> None:
    assert rl.check(minimal_valid_ledger()) == []


def test_finding_str_format() -> None:
    f = rl.Finding("L006", "SC-001", "boom")
    assert str(f) == "L006 SC-001: boom"


# --- one negative test per rule -------------------------------------------------------------


def _l001_schema(d: Doc) -> None:
    d["schema_version"] = 2


def _l001_no_matrix(d: Doc) -> None:
    del d["matrix"]


def _l002_wrong_type(d: Doc) -> None:
    _claim_of(d, "SC-002")["title"] = 5


def _l002_missing_field(d: Doc) -> None:
    del _claim_of(d, "SC-002")["journey"]


def _l003_status(d: Doc) -> None:
    _claim_of(d, "SC-002")["status"] = "great"


def _l003_evidence_class(d: Doc) -> None:
    _claim_of(d, "REL-CANDIDATE")["evidence"][0]["class"] = "vibes"


def _l003_arch(d: Doc) -> None:
    d["matrix"][0]["arch"] = "riscv"


def _l004_dup(d: Doc) -> None:
    d["claim"].append(copy.deepcopy(_claim_of(d, "SC-003")))


def _l005_owner(d: Doc) -> None:
    _claim_of(d, "SC-004")["owner"] = ""


def _l006_no_evidence(d: Doc) -> None:
    del _claim_of(d, "REL-CANDIDATE")["evidence"]


def _l006_no_revision(d: Doc) -> None:
    del _claim_of(d, "REL-CANDIDATE")["revision"]


def _l006_empty_observed(d: Doc) -> None:
    _claim_of(d, "REL-CANDIDATE")["evidence"][0]["observed"] = " "


def _l007_no_digest(d: Doc) -> None:
    claim = _claim_of(d, "REL-CANDIDATE")
    claim["evidence"][0]["class"] = "packaged"


def _l008_no_follow_up(d: Doc) -> None:
    del _claim_of(d, "SC-005")["follow_up"]


def _l008_bad_format(d: Doc) -> None:
    _claim_of(d, "SC-005")["follow_up"] = ["someday"]


def _l009_untraced(d: Doc) -> None:
    d["claim"] = [c for c in d["claim"] if c["id"] != "SC-007"]


def _l010_matrix(d: Doc) -> None:
    d["matrix"][0]["claims"] = ["NOPE-1"]


def _l010_gating(d: Doc) -> None:
    d["decision"][0]["gating"] = ["NOPE-1"]


def _l010_pending(d: Doc) -> None:
    d["pending"][0]["affects"] = ["NOPE-1"]


def _l011_supported_unproven(d: Doc) -> None:
    row = d["matrix"][0]
    row["classification"] = "supported"
    row["claims"] = ["SC-001"]


def _l011_supported_inspection_only(d: Doc) -> None:
    row = d["matrix"][0]
    row["classification"] = "supported"
    row["claims"] = ["REL-CANDIDATE"]


def _l012_matrix_loses(d: Doc) -> None:
    d["matrix"][0]["loses"] = ""


def _l012_excluded_loses(d: Doc) -> None:
    d["decision"][0]["excluded"][0]["loses"] = ""


def _l013_two_adopted(d: Doc) -> None:
    second = copy.deepcopy(d["decision"][0])
    second["id"] = "DEC-2026-12-16"
    d["decision"].append(second)


def _l013_rule_text(d: Doc) -> None:
    d["decision"][0]["rule"] = "Ship it whenever."


def _l013_unknown_revision(d: Doc) -> None:
    d["decision"][0]["ledger_revision"] = "cand-1999-01-01"


def _l013_not_first(d: Doc) -> None:
    older = copy.deepcopy(d["decision"][0])
    older["id"] = "DEC-2026-12-01"
    older["status"] = "superseded"
    d["decision"].insert(0, older)


def _l014_no_tests_no_proof(d: Doc) -> None:
    _claim_of(d, "SC-006")["missing_proof"] = ""


def _l014_unverified_no_proof(d: Doc) -> None:
    claim = _claim_of(d, "SC-006")
    claim["missing_proof"] = ""
    claim["tests"] = [{"path": "backend/tests/x.py", "names": ["t"], "class": "mocked"}]


def _l015_short_sha(d: Doc) -> None:
    d["candidate"]["release_commit"] = "abc1234"


def _l015_bad_digest(d: Doc) -> None:
    d["candidate"]["tags"][0]["platform_digests"]["linux/amd64"] = "sha256:XYZ"


def _l015_unresolved_with_platforms(d: Doc) -> None:
    d["candidate"]["tags"][1]["digest"] = "unresolved"


def _l016_pat(d: Doc) -> None:
    _claim_of(d, "SC-008")["journey"] = "uses ghp_" + "A" * 36


def _l016_pem(d: Doc) -> None:
    _claim_of(d, "SC-008")["journey"] = "-----BEGIN PRIVATE KEY-----"


def _l016_fernet(d: Doc) -> None:
    _claim_of(d, "SC-008")["journey"] = "key " + "A" * 43 + "="


def _l018_matches(d: Doc) -> None:
    d["candidate"]["tags"][0]["matches_release"] = False


def _l018_revision(d: Doc) -> None:
    d["candidate"]["candidate_revision"] = "c" * 40


def _l018_no_version_tag(d: Doc) -> None:
    d["candidate"]["tags"] = d["candidate"]["tags"][:2]


NEGATIVE_CASES: list[tuple[str, Callable[[Doc], None], str]] = [
    ("L001", _l001_schema, "ledger"),
    ("L001", _l001_no_matrix, "ledger"),
    ("L002", _l002_wrong_type, "SC-002"),
    ("L002", _l002_missing_field, "SC-002"),
    ("L003", _l003_status, "SC-002"),
    ("L003", _l003_evidence_class, "REL-CANDIDATE"),
    ("L003", _l003_arch, "matrix"),
    ("L004", _l004_dup, "SC-003"),
    ("L005", _l005_owner, "SC-004"),
    ("L006", _l006_no_evidence, "REL-CANDIDATE"),
    ("L006", _l006_no_revision, "REL-CANDIDATE"),
    ("L006", _l006_empty_observed, "REL-CANDIDATE"),
    ("L007", _l007_no_digest, "REL-CANDIDATE"),
    ("L008", _l008_no_follow_up, "SC-005"),
    ("L008", _l008_bad_format, "SC-005"),
    ("L009", _l009_untraced, "SC-007"),
    ("L010", _l010_matrix, "matrix"),
    ("L010", _l010_gating, "DEC-2026-12-15"),
    ("L010", _l010_pending, "#152"),
    ("L011", _l011_supported_unproven, "matrix"),
    ("L011", _l011_supported_inspection_only, "matrix"),
    ("L012", _l012_matrix_loses, "matrix"),
    ("L012", _l012_excluded_loses, "DEC-2026-12-15"),
    ("L013", _l013_two_adopted, "decision"),
    ("L013", _l013_rule_text, "DEC-2026-12-15"),
    ("L013", _l013_unknown_revision, "DEC-2026-12-15"),
    ("L013", _l013_not_first, "DEC-2026-12-01"),
    ("L014", _l014_no_tests_no_proof, "SC-006"),
    ("L014", _l014_unverified_no_proof, "SC-006"),
    ("L015", _l015_short_sha, "cand-2026-12-15"),
    ("L015", _l015_bad_digest, "cand-2026-12-15/latest"),
    ("L015", _l015_unresolved_with_platforms, "cand-2026-12-15/1"),
    ("L016", _l016_pat, "SC-008"),
    ("L016", _l016_pem, "SC-008"),
    ("L016", _l016_fernet, "SC-008"),
    ("L018", _l018_matches, "cand-2026-12-15/latest"),
    ("L018", _l018_revision, "cand-2026-12-15"),
    ("L018", _l018_no_version_tag, "cand-2026-12-15"),
]


@pytest.mark.parametrize(
    ("code", "mutate", "subject"),
    NEGATIVE_CASES,
    ids=[f"{c}-{m.__name__.removeprefix('_' + c.lower() + '_')}" for c, m, _ in NEGATIVE_CASES],
)
def test_rule_rejects_broken_ledger(code: str, mutate: Callable[[Doc], None], subject: str) -> None:
    doc = minimal_valid_ledger()
    mutate(doc)
    findings = rl.check(doc)
    matching = [f for f in findings if f.code == code]
    assert matching, f"{code} not reported; got {[str(f) for f in findings]}"
    assert any(f.subject.startswith(subject) for f in matching), [str(f) for f in matching]
    assert codes(findings) == {code}, [str(f) for f in findings]


def test_every_rule_code_has_a_negative_test() -> None:
    covered = {c for c, _, _ in NEGATIVE_CASES} | {"L017"}
    assert covered == {f"L{n:03d}" for n in range(1, 19)}


# --- render and view drift (L017) -----------------------------------------------------------


def test_render_is_deterministic() -> None:
    doc = minimal_valid_ledger()
    first, second = rl.render(doc), rl.render(copy.deepcopy(doc))
    assert first == second
    assert first.endswith("\n") and not first.endswith("\n\n")
    assert "\r" not in first
    assert rl.BANNER in first


def test_render_escapes_cells() -> None:
    doc = minimal_valid_ledger()
    _claim_of(doc, "SC-001")["missing_proof"] = "needs a|b\nand more"
    text = rl.render(doc)
    assert "needs a\\|b<br>and more" in text


def test_render_orders_attention_groups_and_matrix_paths() -> None:
    doc = minimal_valid_ledger()
    _claim_of(doc, "SC-001")["status"] = "contradicted"
    _claim_of(doc, "SC-001")["evidence"] = [
        {
            "date": dt.date(2026, 12, 15),
            "class": "inspection",
            "environment": "docs",
            "steps": "read it",
            "expected": "a",
            "observed": "b",
            "revision": SHA_A,
        }
    ]
    text = rl.render(doc)
    assert text.index("### Contradicted") < text.index("### Failed") < text.index("### Unverified")
    positions = [text.index(f"### {p}\n") for p in rl.PATHS]
    assert positions == sorted(positions)
    assert text.index("## Needs attention") < text.index("## Verified")
    assert text.index("## Support matrix") < text.index("## Scope decision")
    assert text.index("## Pending changes") < text.index("## Candidate history")
    assert text.index("## Candidate history") < text.index("## Claim detail")


def test_view_drift_is_L017() -> None:
    doc = minimal_valid_ledger()
    assert rl.check(doc, view_text=rl.render(doc)) == []
    findings = rl.check(doc, view_text=rl.render(doc) + "x")
    assert codes(findings) == {"L017"}


# --- load and CLI ---------------------------------------------------------------------------


def _write_toml(path: Path, doc: Doc) -> None:
    path.write_text(rl_to_toml(doc), encoding="utf-8")


def rl_to_toml(doc: Doc) -> str:
    """Minimal TOML writer for the test fixture (only the shapes the fixture uses)."""

    def scalar(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, dt.date):
            return v.isoformat()
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, str):
            return json.dumps(v)
        if isinstance(v, list):
            return "[" + ", ".join(scalar(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{ " + ", ".join(f"{json.dumps(k)} = {scalar(x)}" for k, x in v.items()) + " }"
        raise TypeError(type(v))

    def emit(header: str, table: Doc, lines: list[str]) -> None:
        simple = {k: v for k, v in table.items() if not _is_tables(v)}
        lines.append(header)
        lines.extend(f"{k} = {scalar(v)}" for k, v in simple.items())
        lines.append("")
        for k, v in table.items():
            if _is_tables(v):
                for item in v:
                    emit(f"[[{header.strip('[]')}.{k}]]", item, lines)

    def _is_tables(v: Any) -> bool:
        return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)

    lines = [f"{k} = {scalar(v)}" for k, v in doc.items() if not isinstance(v, (dict, list))]
    lines.append("")
    for key, value in doc.items():
        if isinstance(value, dict):
            emit(f"[{key}]", value, lines)
        elif _is_tables(value):
            for item in value:
                emit(f"[[{key}]]", item, lines)
        elif isinstance(value, list):
            lines.append(f"{key} = {scalar(value)}")
    return "\n".join(lines) + "\n"


def test_load_missing_and_malformed_raise_l001(tmp_path: Path) -> None:
    with pytest.raises(rl.LedgerLoadError, match="^L001 ledger: "):
        rl.load(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("schema_version = = 1", encoding="utf-8")
    with pytest.raises(rl.LedgerLoadError, match="^L001 ledger: "):
        rl.load(bad)


def test_cli_check_render_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ledger = tmp_path / "ledger.toml"
    view = tmp_path / "LEDGER.md"
    _write_toml(ledger, minimal_valid_ledger())
    assert rl.main(["render", "--ledger", str(ledger), "--write", str(view)]) == 0
    capsys.readouterr()
    assert rl.main(["check", "--ledger", str(ledger), "--view", str(view)]) == 0
    out = capsys.readouterr().out
    assert out.startswith(
        "ledger OK: 11 claims (1 verified, 10 unverified, 0 failed, 0 contradicted)"
    )
    assert out.rstrip().endswith("1 matrix rows")

    view.write_text(view.read_text(encoding="utf-8") + "drift\n", encoding="utf-8")
    assert rl.main(["check", "--ledger", str(ledger), "--view", str(view)]) == 1
    assert "L017 ledger:" in capsys.readouterr().err
    assert rl.main(["check", "--ledger", str(ledger), "--no-view"]) == 0


def test_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rl.main(["check", "--ledger", str(tmp_path / "missing.toml"), "--no-view"]) == 2
    assert capsys.readouterr().err.startswith("L001 ledger:")
    with pytest.raises(SystemExit) as exc:
        rl.main(["bogus"])
    assert exc.value.code == 2
    broken = minimal_valid_ledger()
    _claim_of(broken, "SC-004")["owner"] = ""
    ledger = tmp_path / "ledger.toml"
    _write_toml(ledger, broken)
    assert rl.main(["check", "--ledger", str(ledger), "--no-view"]) == 1
    assert "L005 SC-004:" in capsys.readouterr().err


def test_cli_findings_are_sorted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    broken = minimal_valid_ledger()
    _claim_of(broken, "SC-004")["owner"] = ""
    _claim_of(broken, "SC-002")["owner"] = ""
    ledger = tmp_path / "ledger.toml"
    _write_toml(ledger, broken)
    rl.main(["check", "--ledger", str(ledger), "--no-view"])
    lines = capsys.readouterr().err.strip().splitlines()
    assert lines == sorted(lines)


# --- compare (no network) -------------------------------------------------------------------

API = "https://api.github.com/repos/o/r"
REG = "https://ghcr.io/v2/o/r/manifests"
A = "sha256:" + "a" * 64
B = "sha256:" + "b" * 64
PLAT_AMD = "sha256:" + "c" * 64
PLAT_ARM = "sha256:" + "d" * 64
ATTEST = "sha256:" + "e" * 64


def _index(*, with_attestation: bool = True) -> bytes:
    manifests: list[dict[str, Any]] = [
        {"digest": PLAT_AMD, "platform": {"os": "linux", "architecture": "amd64"}},
        {"digest": PLAT_ARM, "platform": {"os": "linux", "architecture": "arm64"}},
    ]
    if with_attestation:
        manifests.append(
            {"digest": ATTEST, "platform": {"os": "unknown", "architecture": "unknown"}}
        )
    return json.dumps({"manifests": manifests}).encode()


def _fake_fetch(
    calls: list[tuple[str, str, dict[str, str]]],
    *,
    tag_digests: dict[str, str],
    fail_tags: tuple[str, ...] = (),
) -> Callable[..., Any]:
    def fetch(method: str, url: str, headers: dict[str, str] | None = None) -> Any:
        calls.append((method, url, dict(headers or {})))
        ok = lambda body: rl.Response(200, {}, json.dumps(body).encode())  # noqa: E731
        if url == f"{API}/releases/latest":
            return ok({"tag_name": "v1.2.3"})
        if url == f"{API}/commits/v1.2.3":
            return ok({"sha": SHA_A})
        if url == f"{API}/commits/main":
            return ok({"sha": SHA_B})
        if url == f"{API}/compare/v1.2.3...{SHA_B}":
            return ok({"ahead_by": 7})
        if url.startswith("https://ghcr.io/token?"):
            assert "scope=repository:o/r:pull" in url
            return ok({"token": "anon-token"})
        if url.startswith(REG + "/"):
            tag = url.removeprefix(REG + "/")
            if tag in fail_tags:
                return rl.Response(404, {}, b"{}")
            if method == "HEAD":
                return rl.Response(200, {"docker-content-digest": tag_digests[tag]}, b"")
            return rl.Response(200, {}, _index())
        raise AssertionError(f"unexpected request {method} {url}")

    return fetch


def _compare(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> tuple[Doc, list[Any]]:
    calls: list[tuple[str, str, dict[str, str]]] = []
    monkeypatch.setattr(rl, "fetch", _fake_fetch(calls, **kw))
    cand = rl.build_candidate("o/r", "ghcr.io/o/r", "main", today=dt.date(2026, 12, 15))
    return cand, calls


def test_compare_builds_candidate_from_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-be-used")
    digests = {"latest": A, "1": A, "1.2": A, "1.2.3": B}  # moving tags are stale
    cand, calls = _compare(monkeypatch, tag_digests=digests)

    text = rl.candidate_to_toml(cand)
    parsed = tomllib.loads(text)["candidate"]
    assert parsed["id"] == "cand-2026-12-15"
    assert parsed["observed"] == dt.date(2026, 12, 15)
    assert parsed["release_tag"] == "v1.2.3"
    assert parsed["release_commit"] == SHA_A
    assert parsed["main_commit"] == SHA_B
    assert parsed["candidate_revision"] == SHA_B
    assert parsed["commits_ahead"] == 7
    by_tag = {t["tag"]: t for t in parsed["tags"]}
    assert list(by_tag) == ["latest", "1", "1.2", "1.2.3"]
    assert by_tag["1.2.3"]["matches_release"] is True
    for stale in ("latest", "1", "1.2"):
        assert by_tag[stale]["matches_release"] is False
        assert by_tag[stale]["digest"] == A
    assert by_tag["1.2.3"]["digest"] == B
    assert by_tag["1.2.3"]["platforms"] == ["linux/amd64", "linux/arm64"]
    assert by_tag["1.2.3"]["platform_digests"] == {
        "linux/amd64": PLAT_AMD,
        "linux/arm64": PLAT_ARM,
    }
    # No credentials: GitHub requests carry no Authorization header at all.
    github_headers = [h for _, u, h in calls if u.startswith("https://api.github.com")]
    assert github_headers
    assert all("Authorization" not in h and "authorization" not in h for h in github_headers)
    assert all("must-not-be-used" not in str(c) for c in calls)
    # The produced block, dropped into a ledger, satisfies L015/L018.
    doc = minimal_valid_ledger()
    doc["candidate"] = tomllib.loads(text)["candidate"]
    assert not {f.code for f in rl.check(doc)} & {"L015", "L018"}


def test_compare_http_error_yields_unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    digests = {"latest": A, "1": A, "1.2": A, "1.2.3": A}
    cand, _ = _compare(monkeypatch, tag_digests=digests, fail_tags=("1.2",))
    by_tag = {t["tag"]: t for t in cand["tags"]}
    assert by_tag["1.2"]["digest"] == "unresolved"
    assert by_tag["1.2"]["platform_digests"] == {}
    assert by_tag["1.2"]["matches_release"] is False
    assert by_tag["latest"]["matches_release"] is True
    text = rl.candidate_to_toml(cand)
    tomllib.loads(text)  # still valid TOML


def test_compare_unresolved_version_tag_matches_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    digests = {"latest": A, "1": A, "1.2": A, "1.2.3": A}
    cand, _ = _compare(monkeypatch, tag_digests=digests, fail_tags=("1.2.3",))
    assert all(t["matches_release"] is False for t in cand["tags"])


def test_compare_release_lookup_failure_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(method: str, url: str, headers: dict[str, str] | None = None) -> Any:
        raise rl.FetchError("network down")

    monkeypatch.setattr(rl, "fetch", boom)
    assert rl.main(["compare"]) == 3
    assert "compare failed" in capsys.readouterr().err


def test_compare_cli_prints_toml(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []
    digests = {"latest": A, "1": A, "1.2": A, "1.2.3": A}
    monkeypatch.setattr(rl, "fetch", _fake_fetch(calls, tag_digests=digests))
    assert rl.main(["compare", "--repo", "o/r", "--image", "ghcr.io/o/r"]) == 0
    parsed = tomllib.loads(capsys.readouterr().out)
    assert parsed["candidate"]["release_tag"] == "v1.2.3"


def test_script_never_reads_credentials() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert "os.environ" not in source and "getenv" not in source


# --- the committed ledger -------------------------------------------------------------------

LEDGER_PATH = REPO_ROOT / "docs" / "release" / "ledger.toml"
VIEW_PATH = REPO_ROOT / "docs" / "release" / "LEDGER.md"
README_PATH = REPO_ROOT / "README.md"

# Every README `##` section is either a promise section (it must have a claim whose `source`
# cites it) or deliberately carries no promise. A NEW README section fails the test below until
# it is classified here, so the README cannot grow an unqualified promise silently.
README_PROMISE_SECTIONS = {
    "Running Hangar": "README § Running Hangar",
    "How it works": "README § How it works",
    "What Hangar validates": "README § What Hangar validates",
    "Repo-level overrides": "README § Repo-level overrides",
    "Providers": "README § Providers",
    "Security posture": "README § Security posture",
    "License": "README § License",
}
README_NO_PROMISE_SECTIONS = {"Why Hangar", "Documentation"}
README_INTRO_SOURCE = "README § Introduction"


def test_committed_ledger_is_valid_and_view_in_sync() -> None:
    doc = rl.load(LEDGER_PATH)
    view = VIEW_PATH.read_text(encoding="utf-8")
    findings = rl.check(doc, view_text=view)
    assert findings == [], "\n".join(str(f) for f in findings)


def test_committed_ledger_honest_state() -> None:
    doc = rl.load(LEDGER_PATH)
    for row in doc["matrix"]:
        assert row["classification"] != "supported", "no runtime evidence exists yet"
    for claim in doc["claim"]:
        assert claim["owner"].strip()
        assert claim["status"] != "verified" or claim.get("evidence")
    paths = {row["path"] for row in doc["matrix"]}
    assert paths == set(rl.PATHS)
    decision = doc["decision"][0]
    gating = set(decision["gating"])
    flagged = {c["id"] for c in doc["claim"] if c.get("beta_gating")}
    assert flagged == gating


def test_committed_ledger_pointers_exist() -> None:
    doc = rl.load(LEDGER_PATH)
    missing: list[str] = []
    for claim in doc["claim"]:
        for impl in claim["implementation"]:
            rel = re.sub(r":\d+(-\d+)?$", "", impl)
            if not (REPO_ROOT / rel).exists():
                missing.append(f"{claim['id']}: {impl}")
        for test in claim["tests"]:
            test_file = REPO_ROOT / test["path"]
            if not test_file.exists():
                missing.append(f"{claim['id']}: {test['path']}")
                continue
            text = test_file.read_text(encoding="utf-8")
            missing.extend(
                f"{claim['id']}: {test['path']}::{name}"
                for name in test["names"]
                if f"def {name}" not in text
            )
    assert missing == []


def test_every_readme_promise_section_has_a_claim() -> None:
    doc = rl.load(LEDGER_PATH)
    sources = [c["source"] for c in doc["claim"]]
    headings = re.findall(r"^## (.+)$", README_PATH.read_text(encoding="utf-8"), flags=re.M)
    assert headings, "README has no sections?"
    for heading in headings:
        key = heading.split(" — ")[0].strip()
        assert key in README_PROMISE_SECTIONS or key in README_NO_PROMISE_SECTIONS, (
            f"README section '{heading}' is not classified for release qualification; add a claim "
            "citing it and list it in README_PROMISE_SECTIONS"
        )
    for source in README_PROMISE_SECTIONS.values():
        assert any(s.startswith(source) for s in sources), f"no claim cites '{source}'"
    assert any(s.startswith(README_INTRO_SOURCE) for s in sources)
