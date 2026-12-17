"""Webhook HMAC signature verification (FR-033) — now behind the provider seam."""

from __future__ import annotations

import hashlib
import hmac

from hangar.providers.github.adapter import GitHubAdapter

_SECRET = "webhook-secret"
_BODY = b'{"action":"opened"}'
_adapter = GitHubAdapter()


def _hdr(sig: str | None) -> dict[str, str]:
    return {"X-Hub-Signature-256": sig} if sig is not None else {}


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_accepts_correct_signature() -> None:
    assert _adapter.verify_webhook(_hdr(_sign(_SECRET, _BODY)), _BODY, _SECRET) is True


def test_rejects_forged_signature() -> None:
    assert _adapter.verify_webhook(_hdr("sha256=" + "0" * 64), _BODY, _SECRET) is False


def test_rejects_wrong_secret() -> None:
    assert _adapter.verify_webhook(_hdr(_sign("other-secret", _BODY)), _BODY, _SECRET) is False


def test_rejects_missing_signature() -> None:
    assert _adapter.verify_webhook(_hdr(None), _BODY, _SECRET) is False
    assert _adapter.verify_webhook(_hdr(""), _BODY, _SECRET) is False


def test_rejects_unprefixed_signature() -> None:
    raw = hmac.new(_SECRET.encode(), _BODY, hashlib.sha256).hexdigest()
    assert _adapter.verify_webhook(_hdr(raw), _BODY, _SECRET) is False


def test_parse_webhook_normalizes_ci_and_pr_events() -> None:
    import json

    ci = _adapter.parse_webhook(
        {"X-GitHub-Event": "check_suite"},
        json.dumps(
            {
                "repository": {"name": "r", "default_branch": "main"},
                "check_suite": {"conclusion": "failure", "head_branch": "main"},
            }
        ).encode(),
    )
    assert ci is not None and ci.repo_name == "r" and ci.ci_status == "fail"

    pr = _adapter.parse_webhook(
        {"X-GitHub-Event": "pull_request"},
        json.dumps(
            {
                "repository": {"name": "r"},
                "action": "opened",
                "pull_request": {
                    "number": 7,
                    "updated_at": "2026-12-15T10:00:00Z",
                    "user": {"login": "dependabot[bot]"},
                },
            }
        ).encode(),
    )
    assert pr is not None and pr.pr_number == 7 and pr.pr_open is True and pr.pr_is_bot is True
    # Ordered by the PR's own update time (spec 006 FR-020).
    assert pr.event_at is not None and pr.event_at.isoformat() == "2026-12-15T10:00:00+00:00"


def test_parse_webhook_recognizes_renovate_and_humans() -> None:
    import json

    def _pr(login: str, action: str = "opened"):
        return _adapter.parse_webhook(
            {"X-GitHub-Event": "pull_request"},
            json.dumps(
                {
                    "repository": {"name": "r"},
                    "action": action,
                    "pull_request": {
                        "number": 7,
                        "updated_at": "2026-12-15T10:00:00Z",
                        "user": {"login": login},
                    },
                }
            ).encode(),
        )

    # Renovate PRs are dependency-bot PRs, just like Dependabot.
    ren = _pr("renovate[bot]")
    assert ren is not None and ren.pr_open is True and ren.pr_is_bot is True
    # A human PR is not a bot PR; a closed bot PR is reported closed (not a -1 delta).
    assert _pr("octocat").pr_is_bot is False
    closed = _pr("renovate[bot]", "closed")
    assert closed is not None and closed.pr_open is False and closed.pr_number == 7


def test_ci_event_off_the_default_branch_is_not_applied() -> None:
    """Regression (spec 006 review): the snapshot's CI status is the default branch's, so a
    failing run on a feature branch must not mark the repo's CI (and its
    ci_workflow_green determination) failing. An undeterminable branch is left to the poll."""
    import json

    def _ci(run: dict, repo: dict | None = None):
        return _adapter.parse_webhook(
            {"X-GitHub-Event": "workflow_run"},
            json.dumps(
                {"repository": repo or {"name": "r", "default_branch": "main"}, "workflow_run": run}
            ).encode(),
        )

    assert _ci({"conclusion": "failure", "head_branch": "feature/x"}) is None
    assert _ci({"conclusion": "failure"}) is None
    assert _ci({"conclusion": "failure", "head_branch": "main"}, {"name": "r"}) is None
    ok = _ci({"conclusion": "success", "head_branch": "main"})
    assert ok is not None and ok.ci_status == "pass"
