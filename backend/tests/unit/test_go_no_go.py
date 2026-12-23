"""Go/no-go tooling (spec 017): freeze, record and recommendation, promises, the decision record and
the post-promotion public verification. The Docker-backed rehearsal is the go-no-go workflow; here
every rule that decides a recommendation, an approval or a verification is pinned."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "go_no_go", _ROOT / "scripts" / "release" / "go_no_go.py"
)
assert _spec and _spec.loader
gng = importlib.util.module_from_spec(_spec)
sys.modules["go_no_go"] = gng
_spec.loader.exec_module(gng)

LEDGER = tomllib.loads((_ROOT / "docs" / "release" / "ledger.toml").read_text())
TEMPLATE = _ROOT / "docs" / "release" / "decision-record.template.toml"
PLATFORMS = ["linux/amd64", "linux/arm64"]
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
REV = "c" * 40


# --------------------------------------------------------------------------------------
# freeze
# --------------------------------------------------------------------------------------


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    for path in gng.FROZEN_PATHS:
        target = repo / path
        if path == "docs":
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"content of {path}\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-qm", "init"],
        check=True,
    )  # fmt: skip
    return repo


def test_blob_id_is_gits() -> None:
    data = b"hello\n"
    out = subprocess.run(
        ["git", "hash-object", "--stdin"], input=data, capture_output=True, check=True
    )
    assert gng.blob_id(data) == out.stdout.decode().strip()


def test_freeze_records_a_local_build_as_not_a_release_digest(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    frozen = gng.freeze("hangar:rehearsal", "linux/amd64", repo=repo, image_id=lambda _: "sha256:1")
    assert frozen["digest"] is None and frozen["release_digest"] is False
    assert frozen["image_id"] == "sha256:1"
    assert set(frozen["objects"]) == set(gng.FROZEN_PATHS)
    blob = (repo / "docs/quickstart.md").read_bytes()
    assert frozen["objects"]["docs/quickstart.md"] == gng.blob_id(blob)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    assert frozen["revision"] == head.stdout.strip()


def test_freeze_records_a_pushed_digest(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    ref = f"ghcr.io/get2knowio/hangar@{DIGEST}"
    frozen = gng.freeze(ref, "linux/arm64", repo=repo, image_id=lambda _: "sha256:2")
    assert frozen["digest"] == DIGEST and frozen["release_digest"] is True


def test_freeze_refuses_a_malformed_digest_or_a_missing_document(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    with pytest.raises(gng.InputError):
        gng.freeze("x@sha256:nothex", "linux/amd64", repo=repo, image_id=lambda _: "i")
    subprocess.run(
        ["git", "-C", str(repo), "rm", "-q", "docs/release/announcement-draft.md"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-qm", "rm"],
        check=True,
    )  # fmt: skip
    with pytest.raises(gng.InputError, match="announcement-draft"):
        gng.freeze("hangar:x", "linux/amd64", repo=repo, image_id=lambda _: "i")


def test_every_frozen_document_exists() -> None:
    for path in gng.FROZEN_PATHS:
        assert (_ROOT / path).exists(), path


# --------------------------------------------------------------------------------------
# promises and risks
# --------------------------------------------------------------------------------------


def test_promises_lists_unverified_and_unknown_claims_only(tmp_path: Path) -> None:
    ledger = {
        "claim": [
            {"id": "GOOD-ONE", "status": "verified"},
            {"id": "BAD-ONE", "status": "unverified"},
        ]
    }
    surface = tmp_path / "a.md"
    surface.write_text(
        "fine <!-- claim: GOOD-ONE -->\nnot yet <!-- claim: BAD-ONE -->\n"
        "made up <!--claim:NOT-THERE-->\nprose naming <!-- claim: ID --> is not a marker\n"
    )
    found = gng.promises([surface], ledger)
    assert [(p.line, p.claim, p.status) for p in found] == [
        (2, "BAD-ONE", "unverified"),
        (3, "NOT-THERE", "unknown"),
    ]


def test_every_promise_in_the_draft_names_a_real_claim() -> None:
    found = gng.promises([gng.ANNOUNCEMENT], LEDGER)
    assert found, "the draft carries no claim-marked promise"
    assert all(p.status != "unknown" for p in found), [p for p in found if p.status == "unknown"]


def test_unresolved_risks_are_the_unverified_gating_claims() -> None:
    adopted = next(d for d in LEDGER["decision"] if d["status"] == "adopted")
    status = {c["id"]: c["status"] for c in LEDGER["claim"]}
    want = [g for g in adopted["gating"] if status.get(g) != "verified"]
    assert [r["claim"] for r in gng.unresolved_risks(LEDGER)] == want


def test_matrix_rows_are_promised_only_when_supported() -> None:
    rows = gng.matrix_paths(
        {
            "matrix": [
                {"path": "github-app", "classification": "supported"},
                {"path": "gitea", "classification": "experimental"},
            ]
        }
    )
    assert rows[0]["rehearsal"].startswith("owner-held")
    assert rows[1]["rehearsal"].startswith("not promised")


# --------------------------------------------------------------------------------------
# record
# --------------------------------------------------------------------------------------

JOURNEY_STEPS = ["fetch", "demo-up", "ui:demo", "env", "up", "health", "ui:live", "restart",
                 "ui:restart", "leave-demo", "verify"]  # fmt: skip
OPERATOR_STEPS = ["setup", "protected-access", "scoped-sync", "score-explanation",
                  "stale-data-recovery", "reviewed-pr", "verified-pass", "audit-review",
                  "artifacts-secret-free"]  # fmt: skip
RECOVERY_STEPS = ["setup", "seed-previous", "backup-pre-upgrade", "upgrade-1", "restart-noop",
                  "upgrade-2", "restore-clean-instance", "rollback", "image-only-downgrade",
                  "artifacts-secret-free"]  # fmt: skip
STARTS = gng.upgrade_starts()  # deploy/upgrade-starts.json: every start is rehearsed


def _leg(root: Path, platform: str, image: str = "hangar:rehearsal", digest: str | None = None,
         objects: dict[str, str] | None = None) -> Path:  # fmt: skip
    leg = root / f"gng-{platform.replace('/', '_')}"
    for sub in ("journey", "operator", *(f"recovery-{r}" for r in STARTS)):
        (leg / sub).mkdir(parents=True)
    frozen = {
        "image": image,
        "digest": digest,
        "image_id": "sha256:" + "d" * 64,
        "release_digest": digest is not None,
        "revision": REV,
        "platform": platform,
        "objects": objects or {"docs": "1" * 40},
        "frozen_at": "2026-12-16T00:00:00+00:00",
    }
    (leg / "frozen-inputs.json").write_text(json.dumps(frozen))
    (leg / "journey" / "journey-report.json").write_text(json.dumps({
        "result": "pass", "image": image, "failed_step": None,
        "steps": [{"step": s, "seconds": 1.0, "exit": 0} for s in JOURNEY_STEPS],
    }))  # fmt: skip
    (leg / "operator" / "operator-rehearsal.json").write_text(json.dumps({
        "result": "pass", "image": image, "platform": platform, "revision": REV,
        "steps": [{"name": s, "result": "pass", "elapsed_seconds": 2.0} for s in OPERATOR_STEPS],
    }))  # fmt: skip
    for start in STARTS:
        (leg / f"recovery-{start}" / "rehearsal-report.json").write_text(json.dumps({
            "result": "pass", "image": image, "platform": platform, "revision": REV,
            "from": start,
            "scenarios": [
                {"name": s, "result": "observed" if s == "image-only-downgrade" else "pass",
                 "elapsed_seconds": 3.0}
                for s in RECOVERY_STEPS
            ],
        }))  # fmt: skip
    return leg


def _edit(path: Path, fn: Any) -> None:
    data = json.loads(path.read_text())
    fn(data)
    path.write_text(json.dumps(data))


def _record(root: Path, ledger: dict[str, Any] | None = LEDGER, surfaces: list[Path] | None = None) -> dict[str, Any]:  # fmt: skip
    return gng.build_record(
        gng.discover_legs(root),
        ledger,
        PLATFORMS,
        surfaces if surfaces is not None else [gng.ANNOUNCEMENT],
    )


def test_a_passing_pull_request_build_is_hold_never_go(tmp_path: Path) -> None:
    for p in PLATFORMS:
        _leg(tmp_path, p)
    record = _record(tmp_path)
    assert record["recommendation"] == "hold"
    assert any("not a release digest" in r for r in record["reasons"])
    assert any("owner-held" in r for r in record["reasons"])
    assert not record["failures"]
    names = {r["step"] for r in record["rehearsal"]}
    assert names == {n for n, _ in gng.REHEARSAL} and len(names) == 10
    assert all(r["outcome"] == "pass" for r in record["rehearsal"])
    assert len(record["rehearsal"]) == 10 * len(PLATFORMS)
    clean = next(r for r in record["rehearsal"] if r["step"] == "clean install")
    assert clean["seconds"] == 7.0  # the seven required journey steps, one second each
    assert "go" not in {record["recommendation"]}


def test_nothing_open_is_ready_for_the_owner_not_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for p in PLATFORMS:
        _leg(tmp_path, p, image=f"ghcr.io/get2knowio/hangar@{DIGEST}", digest=DIGEST)
    ledger = copy.deepcopy(LEDGER)
    for claim in ledger["claim"]:
        claim["status"] = "verified"  # only for the recommendation rule; never written anywhere
    monkeypatch.setattr(gng.release_ledger, "check", lambda _doc: [])
    assert _record(tmp_path, ledger, surfaces=[])["recommendation"] == "hold"  # owner-held
    monkeypatch.setattr(gng, "OWNER_HELD", ())
    record = _record(tmp_path, ledger, surfaces=[])
    assert record["recommendation"] == "ready-for-owner-decision"
    assert set(gng.RECOMMENDATIONS) == {"no-go", "hold", "ready-for-owner-decision"}


def test_a_failed_step_is_no_go_and_named(tmp_path: Path) -> None:
    for p in PLATFORMS:
        _leg(tmp_path, p)
    report = tmp_path / "gng-linux_arm64" / "operator" / "operator-rehearsal.json"

    def fail(d: dict[str, Any]) -> None:
        d["result"] = "fail"
        d["steps"][6] = {
            "name": "verified-pass",
            "result": "fail",
            "elapsed_seconds": 1,
            "error": "boom",
        }

    _edit(report, fail)
    record = _record(tmp_path)
    assert record["recommendation"] == "no-go"
    assert any("verified-pass" in r and "boom" in r for r in record["reasons"])
    assert [(f["platform"], f["step"]) for f in record["failures"]] == [
        ("linux/arm64", "verified-pass")
    ]


def test_a_missing_platform_leg_report_or_step_is_no_go(tmp_path: Path) -> None:
    _leg(tmp_path, "linux/amd64")
    record = _record(tmp_path)
    assert record["recommendation"] == "no-go"
    assert "claimed platform linux/arm64 has no rehearsal leg" in record["reasons"]

    leg = _leg(tmp_path, "linux/arm64")
    (leg / "recovery-v0.4.0" / "rehearsal-report.json").unlink()
    assert "linux/arm64: the recovery@v0.4.0 report is missing" in _record(tmp_path)["reasons"]

    _leg(tmp_path / "b", "linux/amd64")
    leg = _leg(tmp_path / "b", "linux/arm64")
    _edit(leg / "journey" / "journey-report.json", lambda d: d["steps"].pop(0))
    record = _record(tmp_path / "b")
    assert record["recommendation"] == "no-go"
    assert any("journey step 'fetch' missing (clean install)" in r for r in record["reasons"])


def test_a_report_for_another_candidate_is_refused(tmp_path: Path) -> None:
    for p in PLATFORMS:
        _leg(tmp_path, p)
    leg = tmp_path / "gng-linux_amd64"
    _edit(leg / "journey" / "journey-report.json", lambda d: d.update(image="hangar:other"))
    _edit(leg / "recovery-v0.3.11" / "rehearsal-report.json", lambda d: d.update(revision="e" * 40))
    reasons = _record(tmp_path)["reasons"]
    assert sum("not for the frozen candidate" in r for r in reasons) == 2


def test_every_starting_release_is_a_required_recovery_component(tmp_path: Path) -> None:
    """The upgrade is rehearsed from each start in deploy/upgrade-starts.json. A start without
    its report, a failing start, a report for an unlisted start and two reports from one start
    are each no-go; none is passed by omission."""
    # The legacy release, the first managed one, and the first past spec 018's migration.
    assert STARTS == ("v0.3.11", "v0.4.0", "v0.5.0")
    for p in PLATFORMS:
        _leg(tmp_path, p)
    record = _record(tmp_path)
    upgrade = [r for r in record["rehearsal"] if r["step"] == "upgrade"]
    assert all(r["outcome"] == "pass" for r in upgrade) and len(upgrade) == len(PLATFORMS)
    for start in STARTS:
        assert f"recovery@{start}:upgrade-1" in upgrade[0]["evidence"]
    backup = next(r for r in record["rehearsal"] if r["step"] == "backup restore")
    for start in STARTS:
        assert f"recovery@{start}:rollback" in backup["evidence"]

    leg = tmp_path / "gng-linux_amd64"

    def fail_upgrade(d: dict[str, Any]) -> None:
        d["result"] = "fail"
        d["scenarios"][3] = {"name": "upgrade-1", "result": "fail", "elapsed_seconds": 1,
                             "error": "schema.migrate.upgrade not emitted"}  # fmt: skip

    _edit(leg / "recovery-v0.4.0" / "rehearsal-report.json", fail_upgrade)
    reasons = _record(tmp_path)["reasons"]
    assert "linux/amd64: the recovery@v0.4.0 rehearsal did not pass" in reasons
    assert any("recovery@v0.4.0 step 'upgrade-1' failed (upgrade)" in r for r in reasons)

    for p in PLATFORMS:
        _leg(tmp_path / "b", p)
    leg = tmp_path / "b" / "gng-linux_amd64"
    _edit(leg / "recovery-v0.4.0" / "rehearsal-report.json", lambda d: d.pop("from"))
    reasons = _record(tmp_path / "b")["reasons"]
    assert "linux/amd64: the recovery@v0.4.0 report is missing" in reasons
    assert any("is from None, not a rehearsed start" in r for r in reasons)

    for p in PLATFORMS:
        _leg(tmp_path / "c", p)
    leg = tmp_path / "c" / "gng-linux_arm64"
    _edit(
        leg / "recovery-v0.4.0" / "rehearsal-report.json", lambda d: d.update({"from": "v0.3.11"})
    )
    reasons = _record(tmp_path / "c")["reasons"]
    assert "linux/arm64: more than one recovery report from v0.3.11" in reasons
    assert _record(tmp_path / "c")["recommendation"] == "no-go"

    # The newest start is required like the others: its report missing on one leg is no-go.
    for p in PLATFORMS:
        _leg(tmp_path / "d", p)
    (tmp_path / "d" / "gng-linux_arm64" / "recovery-v0.5.0" / "rehearsal-report.json").unlink()
    record = _record(tmp_path / "d")
    assert "linux/arm64: the recovery@v0.5.0 report is missing" in record["reasons"]
    assert record["recommendation"] == "no-go"


def test_the_starting_releases_file_is_read_strictly(tmp_path: Path) -> None:
    bad = tmp_path / "starts.json"
    for text in (
        "{",
        '{"starts": []}',
        '{"starts": [{"release": "v1.0.0"}, {"release": "v1.0.0"}]}',
    ):
        bad.write_text(text)
        with pytest.raises(gng.InputError):
            gng.upgrade_starts(bad)


def test_legs_that_froze_different_documents_are_no_go(tmp_path: Path) -> None:
    _leg(tmp_path, "linux/amd64", objects={"docs": "1" * 40})
    _leg(tmp_path, "linux/arm64", objects={"docs": "2" * 40})
    assert "the legs froze different revisions or documents" in _record(tmp_path)["reasons"]


def test_an_unreadable_ledger_is_no_go(tmp_path: Path) -> None:
    for p in PLATFORMS:
        _leg(tmp_path, p)
    assert _record(tmp_path, ledger=None)["recommendation"] == "no-go"


def test_record_cli_writes_json_and_markdown_and_exit_codes(tmp_path: Path) -> None:
    for p in PLATFORMS:
        _leg(tmp_path / "r", p)
    out = tmp_path / "out"
    assert gng.main(["record", "--reports", str(tmp_path / "r"), "--out", str(out)]) == 0
    record = json.loads((out / "go-no-go-record.json").read_text())
    assert record["recommendation"] == "hold"
    md = (out / "go-no-go-record.md").read_text()
    assert "recommendation: **hold**" in md and "| one reviewed PR | linux/arm64 | pass |" in md
    (tmp_path / "r" / "gng-linux_arm64" / "frozen-inputs.json").unlink()
    assert gng.main(["record", "--reports", str(tmp_path / "r"), "--out", str(out)]) == 1


# --------------------------------------------------------------------------------------
# decision record
# --------------------------------------------------------------------------------------


def _template() -> dict[str, Any]:
    return tomllib.loads(TEMPLATE.read_text())


def _approved() -> dict[str, Any]:
    doc = _template()
    doc["candidate"].update(version="0.4.0", digest=DIGEST, revision=REV, frozen_inputs="run/1")
    doc["recommendation"].update(value="hold", record="run/1")
    doc["risk"] = [{"risk": "r", "owner": "@o", "mitigation": "m", "accepted_by": "@pofallon"}]
    doc["tester"] = [
        {
            "who": "tester A",
            "path": "quickstart",
            "date": "2026-12-20",
            "feedback": "private: vault",
            "blocking": False,
        }
    ]
    for key in doc["public_links"]:
        doc["public_links"][key] = f"https://example.invalid/{key}"
    doc["rollback_drill"].update(
        date="2026-12-19", from_digest=DIGEST, to_digest=OTHER, result="pass", evidence="run/2"
    )
    for cov in doc["coverage"]:
        cov["assignee"] = "@pofallon"
    doc["post_promotion"].update(
        result="verified", digest=DIGEST, evidence="run/3", date="2026-12-21"
    )
    doc["unsupported_promises"] = 0
    for name in ("promote", "announce"):
        doc["approvals"][name] = {
            "approved": True, "approver": "@pofallon", "date": "2026-12-21", "digest": DIGEST,
            "statement": f"I approve {name}.",
        }  # fmt: skip
    return doc


def _codes(doc: dict[str, Any]) -> set[str]:
    return {p.code for p in gng.check_decision(doc)[0]}


def test_the_template_is_valid_and_approves_nothing() -> None:
    problems, state = gng.check_decision(_template())
    assert problems == [] and state == {"promote": False, "announce": False}
    assert gng.main(["check-decision", str(TEMPLATE)]) == 0


def test_a_complete_record_approves_both() -> None:
    problems, state = gng.check_decision(_approved())
    assert problems == [] and state == {"promote": True, "announce": True}


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d.pop("owner"), "D001"),
        (lambda d: d["coverage"][0].update(area="vibes"), "D002"),
        (lambda d: d.update(owner=" "), "D003"),
        (lambda d: d["candidate"].update(digest="sha256:short"), "D004"),
        (lambda d: d["approvals"]["promote"].update(approver=""), "D005"),
        (lambda d: d["approvals"]["promote"].update(digest=OTHER), "D006"),
        (lambda d: d["recommendation"].update(value="no-go"), "D007"),
        (lambda d: d["rollback_drill"].update(result="pending"), "D008"),
        (lambda d: d["approvals"]["promote"].update(approved=False), "D009"),
        (lambda d: d["post_promotion"].update(result="mismatch"), "D010"),
        (lambda d: d["post_promotion"].update(digest=OTHER), "D010"),
        (lambda d: d["coverage"][7].update(assignee=""), "D011"),
        (lambda d: d.update(unsupported_promises=3), "D012"),
        (lambda d: d["tester"][0].update(blocking=True), "D013"),
        (lambda d: d["risk"][0].update(accepted_by=""), "D014"),
        (lambda d: d["public_links"].update(release="ghp_" + "A" * 36), "D015"),
        (lambda d: d.update(tester=[]), "D016"),
        (lambda d: d["public_links"].update(announcement=""), "D017"),
    ],
)
def test_each_decision_rule_refuses(mutate: Any, code: str) -> None:
    doc = _approved()
    mutate(doc)
    problems, state = gng.check_decision(doc)
    assert code in {p.code for p in problems}, problems
    assert state == {
        "promote": False,
        "announce": False,
    }  # a record with a problem approves nothing


def test_promote_can_be_approved_without_announce() -> None:
    doc = _approved()
    doc["approvals"]["announce"]["approved"] = False
    doc["post_promotion"].update(result="pending", digest="")
    for cov in doc["coverage"]:
        cov["assignee"] = ""
    doc["unsupported_promises"] = 12
    problems, state = gng.check_decision(doc)
    assert problems == [] and state == {"promote": True, "announce": False}


def test_check_decision_cli_reports_and_fails(tmp_path: Path) -> None:
    bad = tmp_path / "d.toml"
    bad.write_text(TEMPLATE.read_text().replace('owner = "@pofallon"', 'owner = ""'))
    assert gng.main(["check-decision", str(bad)]) == 1
    (tmp_path / "e.toml").write_text("not = [toml")
    assert gng.main(["check-decision", str(tmp_path / "e.toml")]) == 1


# --------------------------------------------------------------------------------------
# verify-public
# --------------------------------------------------------------------------------------

GUIDE = b"# Quickstart\n"
COMPOSE = b"image: ${HANGAR_IMAGE:-ghcr.io/get2knowio/hangar:0.4.0}\n"
DEMO = b"image: ${HANGAR_IMAGE:-ghcr.io/get2knowio/hangar:0.4.0} # demo\n"


class FakeRegistry:
    """Answers reads only; any other attribute access (a write) fails the test."""

    def __init__(self, tag_digest: str | None = DIGEST, platforms: tuple[str, ...] = tuple(PLATFORMS), error: bool = False) -> None:  # fmt: skip
        self.tag_digest = tag_digest
        self.platforms = platforms
        self.error = error

    def digest_of(self, ref: str) -> str | None:
        if self.error:
            raise gng.promotion.RegistryError("registry down")
        return self.tag_digest

    def get_manifest(self, ref: str) -> tuple[bytes, str, str] | None:
        manifests = [
            {
                "digest": "sha256:" + str(i) * 64,
                "platform": {"os": p.split("/")[0], "architecture": p.split("/")[1]},
            }
            for i, p in enumerate(self.platforms, start=1)
        ]
        return (
            json.dumps({"manifests": manifests}).encode(),
            "application/vnd.oci.image.index.v1+json",
            ref,
        )

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"verify-public touched registry.{name}")


def _files(**over: bytes | None) -> dict[str, bytes | None]:
    files: dict[str, bytes | None] = {
        "docs/quickstart.md": GUIDE,
        "deploy/quickstart/compose.yaml": COMPOSE,
        "deploy/quickstart/demo.compose.yaml": DEMO,
    }
    files.update({k.replace("__", "/").replace("_dot_", "."): v for k, v in over.items()})
    return files


def _verify(registry: FakeRegistry | None = None, files: dict[str, bytes | None] | None = None, frozen: bool = True) -> dict[str, Any]:  # fmt: skip
    files = files if files is not None else _files()
    seen: list[str] = []

    def get(url: str) -> bytes | None:
        seen.append(url)
        assert url.startswith("https://raw.githubusercontent.com/get2knowio/hangar/v0.4.0/")
        return files[url.split("/v0.4.0/", 1)[1]]

    frozen_doc = {
        "objects": {
            "docs/quickstart.md": gng.blob_id(GUIDE),
            "deploy/quickstart/compose.yaml": gng.blob_id(COMPOSE),
            "deploy/quickstart/demo.compose.yaml": gng.blob_id(DEMO),
        }
    }
    result = gng.verify_public(
        "0.4.0", DIGEST, registry or FakeRegistry(), PLATFORMS, get, frozen_doc if frozen else None
    )
    assert len(seen) == 3
    return result


def test_verify_public_passes_when_everything_matches() -> None:
    result = _verify()
    assert result["result"] == "verified", result["checks"]
    assert all(c["ok"] for c in result["checks"])


@pytest.mark.parametrize(
    ("registry", "files", "failing"),
    [
        (FakeRegistry(tag_digest=OTHER), None, "resolves to the approved digest"),
        (FakeRegistry(tag_digest=None), None, "resolves to the approved digest"),
        (FakeRegistry(platforms=("linux/amd64",)), None, "every claimed platform"),
        (
            None,
            _files(
                deploy__quickstart__compose_dot_yaml=b"image: ghcr.io/get2knowio/hangar:latest\n"
            ),
            "pins",
        ),
        (
            None,
            _files(docs__quickstart_dot_md=b"# Changed after the rehearsal\n"),
            "rehearsed revision",
        ),
        (None, _files(docs__quickstart_dot_md=None), "is published"),
    ],
)
def test_verify_public_reports_each_mismatch(registry: Any, files: Any, failing: str) -> None:
    result = _verify(registry, files)
    assert result["result"] == "mismatch"
    assert any(failing in c["check"] and not c["ok"] for c in result["checks"]), result["checks"]


def test_verify_public_network_error_exits_3(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    with pytest.raises(gng.NetworkError):
        _verify(FakeRegistry(error=True))
    monkeypatch.setattr(
        gng.promotion.Registry, "for_repo", classmethod(lambda cls, repo: FakeRegistry(error=True))
    )
    assert gng.main(["verify-public", "--version", "0.4.0", "--digest", DIGEST]) == 3


def test_verify_public_refuses_bad_input() -> None:
    with pytest.raises(gng.InputError):
        gng.verify_public("latest", DIGEST, FakeRegistry(), PLATFORMS, lambda u: None)
    with pytest.raises(gng.InputError):
        gng.verify_public("0.4.0", "sha256:x", FakeRegistry(), PLATFORMS, lambda u: None)


# --------------------------------------------------------------------------------------
# publish-nothing and the runbook
# --------------------------------------------------------------------------------------


def test_the_workflow_cannot_publish_anything() -> None:
    text = (_ROOT / ".github" / "workflows" / "go-no-go.yml").read_text()
    assert "permissions: {}" in text
    grants = [
        line.strip()
        for line in text.splitlines()
        if line.strip().endswith((": read", ": write")) and not line.strip().startswith("id:")
    ]
    assert grants and all(g == "contents: read" for g in grants), grants
    for forbidden in ("secrets.", "push: true", "id-token", "packages:", "promotion.py", "cosign",
                      "gh release", "git tag", "git push", "cache-to"):  # fmt: skip
        assert forbidden not in text, forbidden
    # The dispatched reference is validated from the environment, never interpolated into a script.
    assert (
        "${{ inputs.image" in text
        and "grep -Eq '^ghcr\\.io/get2knowio/hangar@sha256:[0-9a-f]{64}$'" in text
    )
    assert text.count("${{ inputs.image") == 1


def test_the_tool_has_no_publishing_subcommand() -> None:
    commands = set(gng.build_parser()._subparsers._group_actions[0].choices)  # type: ignore[union-attr]
    assert commands == {"freeze", "record", "promises", "check-decision", "verify-public"}
    source = (_ROOT / "scripts" / "release" / "go_no_go.py").read_text()
    assert ".retag(" not in source and "push_token" not in source and '"PUT"' not in source


def test_the_runbook_covers_every_area_window_and_action() -> None:
    text = (_ROOT / "docs" / "release" / "go-no-go.md").read_text()
    for needle in ("Install failures", "Provider errors", "Incorrect writes", "Security reports",
                   "first day", "first week", "Pause outreach", "Warn operators",
                   "Withdraw the release", "Publish recovery guidance", "There is no `go`"):  # fmt: skip
        assert needle in text, needle
    template = _template()
    assert {(c["area"], c["window"]) for c in template["coverage"]} == {
        (a, w) for a in gng.AREAS for w in gng.WINDOWS
    }
