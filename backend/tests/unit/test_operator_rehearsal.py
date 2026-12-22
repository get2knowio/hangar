"""The operator rehearsal (spec 017): the assertions it makes about a score, a reviewed PR and the
audit log, the environment it gives the image, and that a failed run still cleans up and reports
without leaking a secret. The Docker-backed run is the go-no-go workflow."""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "operator_rehearsal", _ROOT / "scripts" / "release" / "operator_rehearsal.py"
)
assert _spec and _spec.loader
orh = importlib.util.module_from_spec(_spec)
sys.modules["operator_rehearsal"] = orh
_spec.loader.exec_module(orh)

CONTRACT = _ROOT / "specs" / "017-go-no-go-rehearsal" / "contracts" / "operator-rehearsal.md"


def _scored(cid: str, status: str, suppressed: str | None = None) -> dict[str, Any]:
    return {
        "id": cid,
        "status": status,
        "suppressed_reason": suppressed,
        "scored": True,
        "policy_state": "enabled",
        "accepted_scope": None,
    }


def _preview(cid: str, status: str) -> dict[str, Any]:
    return {
        "id": cid,
        "status": status,
        "suppressed_reason": None,
        "scored": False,
        "policy_state": "preview",
        "accepted_scope": None,
    }


def _detail() -> dict[str, Any]:
    checks = (
        [_scored(f"p{i}", "pass") for i in range(3)]
        + [_scored(f"f{i}", "fail") for i in range(4)]
        + [_scored(f"u{i}", "unknown") for i in range(2)]
        + [_scored("s0", "fail", ".hangar.json")]
    )
    return {
        "score": {
            "enabled": 10,
            "suppressed": 1,
            "denominator": 9,
            "numerator": 3,
            "verified_pass": 3,
            "remediated": 0,
            "pending": 0,
            "working": 0,
            "fail": 4,
            "unknown": 2,
            "unknown_by_reason": {"unavailable": 1, "not_evaluated": 1},
            "preview": 0,
            "preview_fail": 0,
            "repo_accepted": [],
            "not_applicable": 0,
            "not_applicable_ids": [],
            "applicability_overrides": [],
            "preview_not_applicable": 0,
        },  # fmt: skip
        "check_groups": [
            {"group": "A", "checks": checks[:5]},
            {"group": "B", "checks": checks[5:]},
        ],
    }


def _detail_with_preview() -> dict[str, Any]:
    """Two preview checks (issue #263) — one failing, one passing — listed beside the scored
    ones, plus a third preview check this repo accepted into its own score (a pass)."""
    detail = _detail()
    detail["check_groups"].append(
        {
            "group": "Project meta",
            "checks": [
                _preview("readme_badges", "fail"),
                _preview("dependency_graph", "pass"),
                {
                    **_scored("accepted", "pass"),
                    "policy_state": "preview",
                    "accepted_scope": "repo",
                },
            ],
        }
    )
    detail["score"].update(
        enabled=11, denominator=10, numerator=4, verified_pass=4, preview=2, preview_fail=1,
        repo_accepted=["accepted"],
    )  # fmt: skip
    return detail


def _detail_with_not_applicable() -> dict[str, Any]:
    """Spec 018: two scored checks do not apply (one derived, one by an operator override), a
    third is overridden to apply (a pass), and one preview check does not apply either."""
    detail = _detail_with_preview()
    operator = {"source": "operator", "decision": "not_applicable"}
    detail["check_groups"].append(
        {
            "group": "Supply chain",
            "checks": [
                {
                    **_scored("pinned_deps", "not_applicable"),
                    "applicability": {"source": "derived"},
                },
                {**_scored("lockfile", "not_applicable"), "applicability": operator},
                {**_scored("two_fa", "pass"), "applicability": {"source": "operator"}},
                _preview("signed_releases", "not_applicable"),
            ],
        }
    )
    detail["score"].update(
        enabled=14, denominator=11, numerator=5, verified_pass=5, not_applicable=2,
        not_applicable_ids=["pinned_deps", "lockfile"],
        applicability_overrides=["lockfile", "two_fa"], preview_not_applicable=1,
    )  # fmt: skip
    return detail


def test_not_applicable_checks_are_listed_but_in_neither_figure() -> None:
    assert orh.score_reconciles(_detail_with_not_applicable()) == []


def _na_group(d: dict[str, Any]) -> list[dict[str, Any]]:
    return d["check_groups"][-1]["checks"]


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        # Counted in the denominator, or as a pass.
        (lambda d: d["score"].update(not_applicable=1, denominator=12), "not_applicable_ids"),
        (lambda d: _na_group(d)[0].update(status="pass"), "checks show verified_pass"),
        (lambda d: d["score"].update(not_applicable_ids=["pinned_deps", "x"]), "shown not"),
        (lambda d: d["score"].update(applicability_overrides=["lockfile"]), "operator override"),
        (lambda d: d["score"].update(preview_not_applicable=0), "show not_applicable"),
        (lambda d: d["score"].pop("not_applicable_ids"), "missing a count"),
    ],
)
def test_not_applicable_counts_that_do_not_add_up_are_reported(mutate: Any, needle: str) -> None:
    detail = _detail_with_not_applicable()
    mutate(detail)
    problems = orh.score_reconciles(detail)
    assert problems and any(needle in p for p in problems), problems


def test_the_step_list_is_the_contracts() -> None:
    rows = re.findall(r"^\| \d+ \| `([a-z-]+)` \|", CONTRACT.read_text(), re.M)
    assert tuple(rows) == orh.STEPS


def test_a_consistent_score_reconciles() -> None:
    assert orh.score_reconciles(_detail()) == []


def test_preview_checks_are_listed_but_counted_apart() -> None:
    # Listed, but in neither the numerator nor the denominator (issue #263): the scored
    # checks still reproduce the denominator and the preview ones reproduce their own counts.
    assert orh.score_reconciles(_detail_with_preview()) == []


def _first_preview(d: dict[str, Any]) -> dict[str, Any]:
    return d["check_groups"][-1]["checks"][0]


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d["score"].update(denominator=10), "denominator"),
        (lambda d: d["score"].update(numerator=4), "numerator"),
        (lambda d: d["score"].update(fail=5), "fail"),
        (lambda d: d["score"]["unknown_by_reason"].update(unavailable=2), "unknown_by_reason"),
        (lambda d: d["check_groups"][0]["checks"][0].update(status="fail"), "checks show"),
        (lambda d: d["check_groups"][1]["checks"].append({"id": "p0", "status": "pass"}), "twice"),
        (lambda d: d["score"].pop("unknown"), "missing a count"),
        (lambda d: d["score"].pop("preview"), "missing a count"),
        (lambda d: d["check_groups"][0]["checks"][0].pop("scored"), "whether it is scored"),
        # A scored check listed but left out of every count.
        (lambda d: d["check_groups"][0]["checks"].append(_scored("x", "pass")), "checks show"),
    ],
)
def test_a_score_that_does_not_add_up_is_reported(mutate: Any, needle: str) -> None:
    detail = _detail()
    mutate(detail)
    problems = orh.score_reconciles(detail)
    assert problems and any(needle in p for p in problems), problems


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d["score"].update(preview=3), "preview checks listed"),
        (lambda d: d["score"].update(preview_fail=0), "preview checks show fail"),
        (lambda d: _first_preview(d).update(status="pass"), "preview checks show fail"),
        # A preview check counted in the denominator, or a scored one missing from it.
        (lambda d: d["score"].update(enabled=12, denominator=11), "denominator"),
        (lambda d: _first_preview(d).update(scored=True), "scored with policy_state"),
        (lambda d: _first_preview(d).update(policy_state="enabled"), "unscored with policy_state"),
        (lambda d: d["score"].update(repo_accepted=[]), "repo_accepted"),
        (lambda d: d["check_groups"][-1]["checks"].pop(), "scored checks listed"),
    ],
)
def test_preview_counts_that_do_not_add_up_are_reported(mutate: Any, needle: str) -> None:
    detail = _detail_with_preview()
    mutate(detail)
    problems = orh.score_reconciles(detail)
    assert problems and any(needle in p for p in problems), problems


PREVIEW = {"branch": "hangar/license", "base_branch": "main", "path": "LICENSE", "content": "MIT\n"}
PR = {"head": {"ref": "hangar/license"}, "base": {"ref": "main"}, "state": "open"}


def test_a_pr_that_is_the_preview_passes_review() -> None:
    assert orh.pr_matches_preview(PREVIEW, PR, "MIT\n") == []


@pytest.mark.parametrize(
    ("pr", "content", "needle"),
    [
        ({**PR, "head": {"ref": "other"}}, "MIT\n", "head"),
        ({**PR, "base": {"ref": "release"}}, "MIT\n", "base"),
        (PR, "Apache\n", "differs from the preview"),
        (PR, None, "differs from the preview"),
        ({**PR, "state": "closed"}, "MIT\n", "state"),
    ],
)
def test_a_pr_that_is_not_the_preview_fails_review(pr: Any, content: Any, needle: str) -> None:
    problems = orh.pr_matches_preview(PREVIEW, pr, content)
    assert any(needle in p for p in problems), problems


URL = "http://gitea:3000/rehearsal-fleet/api/pulls/1"


def _audit() -> list[dict[str, Any]]:
    mine = [
        {
            "repo_id": "api",
            "check_id": "license",
            "outcome": o,
            "actor": "rehearsal-operator",
            "pr_url": URL,
        }
        for o in orh.EXPECTED_AUDIT
    ]
    other = {
        "repo_id": "web",
        "check_id": "license",
        "outcome": "pr_opened",
        "actor": "x",
        "pr_url": "y",
    }
    return [mine[0], other, *mine[1:]]


def test_the_audit_review_accepts_exactly_the_actions_taken() -> None:
    assert orh.review_audit(_audit(), "api", "license", "rehearsal-operator", URL) == []


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        # The idempotent repeat must not add an entry.
        (lambda a: a.append({**a[0], "outcome": "pr_opened"}), "outcomes"),
        # A fabricated verified entry with no merge behind it.
        (lambda a: a.pop(2), "outcomes"),
        (lambda a: a[0].update(actor="anonymous"), "attributed"),
        (lambda a: a[3].update(pr_url="http://elsewhere/pulls/2"), "names"),
    ],
)
def test_the_audit_review_refuses_anything_else(mutate: Any, needle: str) -> None:
    audit = copy.deepcopy(_audit())
    mutate(audit)
    problems = orh.review_audit(audit, "api", "license", "rehearsal-operator", URL)
    assert any(needle in p for p in problems), problems


def test_leaked_finds_a_secret_in_any_file(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("nothing here")
    (tmp_path / "b.json").write_text('{"token": "s3cr3t-value"}')
    assert orh.leaked(tmp_path.iterdir(), ["s3cr3t-value", ""]) == [str(tmp_path / "b.json")]


class _Stack:
    """A stack whose start fails: the run must still clean up and write an honest report."""

    hangar_url = "http://127.0.0.1:1"
    gitea_url = "http://127.0.0.1:2"
    gitea_for_hangar = "http://gitea:3000"
    gitea_version = ""

    def __init__(self) -> None:
        self.env: dict[str, str] = {}
        self.cleaned = False
        self.logs_saved = False

    def start(self, hangar_env: dict[str, str], gitea_admin: tuple[str, str]) -> None:
        self.env = dict(hangar_env)
        raise orh.StepFailed("docker pull gitea/gitea:1.24.6 failed")

    def stop_provider(self) -> None:  # pragma: no cover - never reached
        raise AssertionError

    def start_provider(self) -> None:  # pragma: no cover - never reached
        raise AssertionError

    def save_logs(self, report: Path) -> None:
        self.logs_saved = True
        (report / "logs").mkdir(exist_ok=True)
        (report / "logs" / "hangar.log").write_text("started\n")

    def cleanup(self) -> None:
        self.cleaned = True


def test_a_failed_setup_cleans_up_and_reports_without_secrets(tmp_path: Path) -> None:
    stack = _Stack()
    rehearsal = orh.Rehearsal(stack, "hangar:rehearsal", "linux/amd64", tmp_path)
    assert rehearsal.execute() == 1
    assert stack.cleaned and stack.logs_saved
    report = json.loads((tmp_path / "operator-rehearsal.json").read_text())
    assert report["result"] == "fail"
    assert [(s["name"], s["result"]) for s in report["steps"]] == [
        ("setup", "fail"),
        ("artifacts-secret-free", "pass"),
    ]
    assert "docker pull" in report["steps"][0]["error"]
    blob = "".join(f.read_text() for f in tmp_path.rglob("*") if f.is_file())
    for secret in rehearsal.secrets():
        assert not secret or secret not in blob


def test_the_image_runs_fail_closed_and_offline_of_demo_data() -> None:
    env = orh.Rehearsal(_Stack(), "i", "linux/amd64", Path("/nonexistent")).hangar_env()
    assert env["HANGAR_ACCESS_MODE"] == "forward-auth"
    assert env["HANGAR_FORWARD_AUTH_ALLOWED_USER"] == orh.OPERATOR
    assert len(env["HANGAR_TRUSTED_PROXY_SECRET"]) >= 32
    assert env["HANGAR_SEED_DEMO_DATA"] == "false"
    assert "HANGAR_TRUSTED_PROXY_CIDR" not in env  # the secret alone decides trust
    documented = (_ROOT / "docs" / "configuration.md").read_text()
    for name in env:
        assert f"`{name}`" in documented, f"{name} is not documented"


def test_a_passing_run_requires_every_step_in_order() -> None:
    assert orh.STEPS[0] == "setup" and orh.STEPS[-1] == "artifacts-secret-free"
    assert {"protected-access", "scoped-sync", "stale-data-recovery", "score-explanation",
            "reviewed-pr", "verified-pass", "audit-review"} <= set(orh.STEPS)  # fmt: skip


# Regression: Gitea answers 405 "Please try again later" while a fresh pull request's
# mergeability is still being computed; the rehearsal failed its verified-pass step on
# that race. Only that answer is retried; every other refusal stays final.
@pytest.mark.parametrize(
    ("status", "body", "pending"),
    [
        (405, {"message": "Please try again later"}, True),
        (405, "Please try again later", True),
        (405, {"message": "Not all required status checks successful"}, False),
        (409, {"message": "Please try again later"}, False),
        (200, None, False),
        (405, None, False),
    ],
)
def test_merge_not_ready_only_waits_out_the_mergeability_race(
    status: int, body: Any, pending: bool
) -> None:
    assert orh.merge_not_ready(status, body) is pending


# Regression (code scanning: clear-text storage): the Hangar container used to get its
# environment from an --env-file written to disk. Secrets must now reach it only through
# the docker client's own environment — never argv, never a file.
def test_docker_stack_passes_secrets_by_name_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    stack = orh.DockerStack("hangar:rehearsal", "linux/amd64", 18095, 13000)
    calls: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def fake_docker(*args: str, check_rc: bool = True, timeout: int = 600, env: Any = None) -> str:
        calls.append((args, dict(env) if env else None))
        return ""

    monkeypatch.setattr(stack, "docker", fake_docker)
    monkeypatch.setattr(stack, "_ensure", lambda image, platform: None)
    monkeypatch.setattr(stack, "wait_gitea", lambda: None)
    monkeypatch.setattr(stack, "wait_hangar", lambda: None)
    secret = "proxy-secret-value-123"
    stack.start({"HANGAR_TRUSTED_PROXY_SECRET": secret, "HANGAR_SEED": "false"}, ("u", "pw"))

    hangar_run = [c for c in calls if c[0][:1] == ("run",) and "hangar:rehearsal" in c[0]]
    assert len(hangar_run) == 1
    args, env = hangar_run[0]
    assert "--env-file" not in args
    assert not any(secret in a for a in args)
    assert "HANGAR_TRUSTED_PROXY_SECRET" in args
    assert env is not None and env["HANGAR_TRUSTED_PROXY_SECRET"] == secret
    assert list(tmp_path.iterdir()) == []
