"""Structure of the release pipeline (spec 005, contracts/release-pipeline.md).

These pin what makes the pipeline trustworthy without running it: a single publishing
trigger, a publish job that cannot run unless every gate passed, least-privilege tokens,
SHA-pinned actions, platforms read from one file, and a Dockerfile built only from locked,
pinned inputs. Regression for issue #202: two triggers plus per-ref concurrency let an older
build overwrite `latest`, `0` and `0.3` after a newer one.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"
GATES = {"checks", "build", "scan", "smoke", "decide", "sign", "verify-signature"}
UNSAFE_IF = re.compile(r"\b(always|failure|cancelled)\s*\(")
SHA_PIN = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _load(path: Path) -> dict[str, Any]:
    doc = yaml.safe_load(path.read_text())
    if True in doc:  # YAML 1.1 reads the `on:` key as a boolean
        doc["on"] = doc.pop(True)
    return doc


@pytest.fixture(scope="module")
def release() -> dict[str, Any]:
    return _load(RELEASE)


def _needs(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs") or []
    return {needs} if isinstance(needs, str) else set(needs)


def _upstream(jobs: dict[str, Any], name: str) -> set[str]:
    seen: set[str] = set()
    todo = list(_needs(jobs[name]))
    while todo:
        cur = todo.pop()
        if cur not in seen:
            seen.add(cur)
            todo.extend(_needs(jobs[cur]))
    return seen


def _perms(job: dict[str, Any]) -> dict[str, str]:
    return dict(job.get("permissions") or {})


def test_tag_push_is_the_only_publishing_trigger(release: dict[str, Any]) -> None:
    on = release["on"]
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"] == {"tags": ["v*"]}
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["inject_gate_failure"]["type"] == "boolean"
    assert inputs["inject_gate_failure"]["default"] is False


def test_no_workflow_level_concurrency_or_permissions(release: dict[str, Any]) -> None:
    assert "concurrency" not in release  # per-ref groups let two versions promote at once
    assert release["permissions"] == {}


def test_job_graph_matches_the_contract(release: dict[str, Any]) -> None:
    jobs = release["jobs"]
    expected = {
        "prepare": set(),
        "checks": {"prepare"},
        "build": {"prepare"},
        "scan": {"prepare", "build"},
        "smoke": {"prepare", "build"},
        "decide": {"prepare", "checks", "build", "scan", "smoke"},
        "sign": {"prepare", "build", "decide"},
        "verify-signature": {"prepare", "build", "sign"},
        "publish": {"prepare", "checks", "build", "scan", "smoke", "decide", "sign"}
        | {"verify-signature"},
        "verify-published": {"prepare", "build", "publish"},
    }
    assert {name: _needs(job) for name, job in jobs.items()} == expected
    assert jobs["checks"]["uses"] == "./.github/workflows/ci.yml"


def test_publish_needs_every_gate_and_nothing_upstream_can_be_skipped(
    release: dict[str, Any],
) -> None:
    jobs = release["jobs"]
    upstream = _upstream(jobs, "publish")
    assert upstream >= GATES
    for name in upstream | {"publish"}:
        job = jobs[name]
        assert "continue-on-error" not in job, name
        assert not UNSAFE_IF.search(str(job.get("if", ""))), name
        for step in job.get("steps") or []:
            assert "continue-on-error" not in step, (name, step.get("name"))
            cond = str(step.get("if", ""))
            if UNSAFE_IF.search(cond):
                # Only report uploads may run after a failure, and only on success-or-failure.
                assert step.get("uses", "").startswith("actions/upload-artifact@"), (name, step)
                assert cond.replace(" ", "") == "${{!cancelled()}}", (name, cond)


def test_sign_and_publish_run_only_for_a_tag_push(release: dict[str, Any]) -> None:
    for name in ("sign", "publish"):
        assert release["jobs"][name]["if"] == "${{ github.event_name == 'push' }}"


def test_promotion_is_serialized_and_never_cancelled(release: dict[str, Any]) -> None:
    assert release["jobs"]["publish"]["concurrency"] == {
        "group": "ghcr-promotion",
        "cancel-in-progress": False,
    }


def test_least_privilege_tokens(release: dict[str, Any]) -> None:
    jobs = release["jobs"]
    for name, job in jobs.items():
        perms = _perms(job)
        assert perms, f"{name} must declare its permissions"
        assert perms.get("contents") in {"read", "write"}, name
        assert (perms.get("packages") == "write") == (name in {"build", "sign", "publish"}), name
        assert (perms.get("id-token") == "write") == (name == "sign"), name
        assert (perms.get("attestations") == "write") == (name == "sign"), name
        assert (perms.get("contents") == "write") == (name == "publish"), name


def test_candidate_is_built_once_with_sbom_and_provenance(release: dict[str, Any]) -> None:
    steps = release["jobs"]["build"]["steps"]
    builds = [s for s in steps if s.get("uses", "").startswith("docker/build-push-action@")]
    assert len(builds) == 1
    with_ = builds[0]["with"]
    assert with_["sbom"] is True
    assert with_["provenance"] == "mode=max"
    assert with_["file"] == "deploy/Dockerfile"
    assert with_["platforms"] == "${{ needs.prepare.outputs.platforms }}"
    assert "candidate_tag" in with_["tags"] or "steps.meta.outputs.tags" in with_["tags"]
    text = RELEASE.read_text()
    assert "candidate-${GITHUB_SHA:0:12}-${RUN_ID}-${RUN_ATTEMPT}" in text
    # No other job builds: everything downstream works on the candidate's digest.
    for name, job in release["jobs"].items():
        if name != "build":
            for step in job.get("steps") or []:
                assert not step.get("uses", "").startswith("docker/build-push-action@"), name


def test_gates_cover_the_prompt(release: dict[str, Any]) -> None:
    text = RELEASE.read_text()
    assert "merge-base --is-ancestor" in text  # reviewed commit: the tag is on main
    assert "promotion.py check-versions" in text
    assert "vuln_triage.py check --strict" in text
    assert "--expect-platforms" in text
    scan = release["jobs"]["scan"]["steps"]
    grype = next(s for s in scan if s.get("uses", "").startswith("anchore/scan-action@"))
    assert grype["with"]["fail-build"] is True
    assert grype["with"]["severity-cutoff"] == "high"
    smoke = release["jobs"]["smoke"]
    assert smoke["runs-on"] == "${{ matrix.runner }}"
    injected = smoke["steps"][0]
    assert "inputs.inject_gate_failure" in injected["if"]
    assert "workflow_dispatch" in injected["if"]
    assert "exit 1" in injected["run"]
    assert any("smoke_image.sh" in str(s.get("run", "")) for s in smoke["steps"])


def test_signature_identity_matches_the_release_record(release: dict[str, Any]) -> None:
    identity = "https://github.com/${{ github.repository }}/.github/workflows/release.yml@${{ github.ref }}"
    for name in ("verify-signature", "verify-published"):
        envs = [s.get("env", {}) for s in release["jobs"][name]["steps"]]
        assert any(e.get("IDENTITY") == identity for e in envs), name
    record = (REPO_ROOT / "scripts" / "release" / "release_record.py").read_text()
    assert 'WORKFLOW_PATH = ".github/workflows/release.yml"' in record
    assert "{WORKFLOW_PATH}@refs/tags/{tag}" in record


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit(path: Path) -> None:
    doc = _load(path)
    for name, job in doc["jobs"].items():
        uses = [job["uses"]] if "uses" in job else []
        uses += [s["uses"] for s in job.get("steps") or [] if "uses" in s]
        for ref in uses:
            if ref.startswith("./"):
                continue
            assert SHA_PIN.match(ref), f"{path.name}:{name} uses {ref}"


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_workflows_name_no_platform(path: Path) -> None:
    assert not re.search(r"linux/(amd64|arm64)", path.read_text()), path.name


def test_platforms_file_claims_native_runners() -> None:
    doc = json.loads((REPO_ROOT / "deploy" / "platforms.json").read_text())
    claimed = {e["platform"]: e["runner"] for e in doc["platforms"]}
    assert claimed == {"linux/amd64": "ubuntu-24.04", "linux/arm64": "ubuntu-24.04-arm"}


def test_ci_is_reusable_and_gates_contract_and_lock() -> None:
    ci = _load(WORKFLOWS / "ci.yml")
    assert "workflow_call" in ci["on"]
    assert {j["name"] for j in ci["jobs"].values()} >= {"Backend", "Frontend"}
    text = (WORKFLOWS / "ci.yml").read_text()
    assert "uv export --locked" in text
    assert "--require-hashes" in text
    assert "npm run gen:api" in text and "git diff --exit-code -- src/lib/api-types.ts" in text
    assert "test -s dist/index.html" in text
    assert "ruff check ../scripts" in text
    # Fail closed: no step in the frontend job is conditional (it used to skip silently).
    assert all("if" not in s for s in ci["jobs"]["frontend"]["steps"])


def test_pr_image_workflow_pushes_nothing() -> None:
    image = _load(WORKFLOWS / "image.yml")
    for job in image["jobs"].values():
        assert _perms(job) == {"contents": "read"}
        for step in job.get("steps") or []:
            if step.get("uses", "").startswith("docker/build-push-action@"):
                assert step["with"]["push"] is False
                assert step["with"]["load"] is True


def test_dockerfile_uses_only_locked_pinned_inputs() -> None:
    text = (REPO_ROOT / "deploy" / "Dockerfile").read_text()
    froms = [line for line in text.splitlines() if line.startswith("FROM ")]
    assert len(froms) == 3
    for line in froms:
        assert re.search(r"@sha256:[0-9a-f]{64}\b", line), line
    assert "--platform=$BUILDPLATFORM" in froms[0] and "AS frontend" in froms[0]
    assert "--platform=$BUILDPLATFORM" in froms[1] and "AS backend-deps" in froms[1]
    assert "--platform" not in froms[2]
    copies = [line for line in text.splitlines() if line.startswith("COPY --from=")]
    assert any(re.search(r"--from=ghcr\.io/astral-sh/uv:[\d.]+@sha256:", c) for c in copies)
    runs = [line for line in text.splitlines() if line.startswith("RUN ")]
    assert "RUN npm ci" in runs and not any("npm install" in r for r in runs)
    assert "uv export --locked" in text
    assert "pip install --require-hashes --no-deps" in text
    assert "pip check" in text
    assert "test -s dist/index.html" in text


def test_pr_image_workflow_rehearses_upgrade_and_recovery() -> None:
    """Spec 007: the rehearsal runs on every pull request, per claimed platform AND per starting
    release in deploy/upgrade-starts.json (v0.3.11 pre-Alembic, v0.4.0 and v0.5.0
    Alembic-managed), on the image built from the PR and each release pinned by digest, and
    keeps each report."""
    image = _load(WORKFLOWS / "image.yml")
    assert "pull_request" in image["on"]
    job = image["jobs"]["rehearsal"]
    assert _needs(job) == {"platforms"}
    assert job["strategy"]["matrix"] == "${{ fromJSON(needs.platforms.outputs.rehearsal) }}"
    assert job["runs-on"] == "${{ matrix.runner }}"
    assert "${{ matrix.from }}" in job["name"] and "${{ matrix.platform }}" in job["name"]
    assert job["env"] == {
        "FROM_RELEASE": "${{ matrix.from }}",
        "PREVIOUS_IMAGE": "${{ matrix.previous }}",
    }
    # The matrix is platforms x starts, read from the data files; no image is named here.
    read = next(s for s in image["jobs"]["platforms"]["steps"] if s.get("id") == "read")["run"]
    assert "deploy/platforms.json" in read and "deploy/upgrade-starts.json" in read
    assert '"previous": s["image"]' in read and '"from": s["release"]' in read
    assert "for s in starts" in read and "for p in include" in read
    assert "sha256:" not in json.dumps(image["jobs"]["rehearsal"])
    starts = json.loads((REPO_ROOT / "deploy" / "upgrade-starts.json").read_text())["starts"]
    assert [s["release"] for s in starts] == ["v0.3.11", "v0.4.0", "v0.5.0"]
    for s in starts:
        assert re.fullmatch(r"ghcr\.io/get2knowio/hangar@sha256:[0-9a-f]{64}", s["image"])
    builds = [s for s in job["steps"] if s.get("uses", "").startswith("docker/build-push-action@")]
    assert len(builds) == 1 and builds[0]["with"]["tags"] == "hangar:rehearsal"
    # Reads the shared cache but never writes it: the smoke job owns the cache.
    assert "cache-to" not in builds[0]["with"]
    run = next(s["run"] for s in job["steps"] if "rehearse.py" in s.get("run", ""))
    assert "--image hangar:rehearsal" in run and '--previous "$PREVIOUS_IMAGE"' in run
    assert '--from "$FROM_RELEASE"' in run
    keep = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert keep["if"] == "${{ !cancelled() }}"
    # One artifact per (start, platform): the reports never overwrite each other.
    assert keep["with"]["name"] == "rehearsal-${{ matrix.from }}-${{ matrix.slug }}"
    assert "if" not in next(s for s in job["steps"] if "rehearse.py" in s.get("run", ""))


def test_go_no_go_rehearses_the_upgrade_from_every_starting_release() -> None:
    """The go/no-go leg runs rehearse.py once per start, each into its own report directory,
    and fails the step if any start fails (the record then requires each start's report)."""
    gng = _load(WORKFLOWS / "go-no-go.yml")
    step = next(s for s in gng["jobs"]["rehearse"]["steps"] if "rehearse.py" in s.get("run", ""))
    run = step["run"]
    assert "deploy/upgrade-starts.json" in run
    assert '--from "$release" --previous "$previous"' in run
    assert '--report-dir "gng/recovery-$release" < /dev/null || rc=1' in run
    assert 'exit "$rc"' in run
    assert "PREVIOUS_IMAGE" not in json.dumps(gng["jobs"]["rehearse"])
