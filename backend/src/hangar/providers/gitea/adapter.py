"""Gitea adapter — read + PR-first remediation ``RepoProvider`` (Constitution I, FR-025).

A Gitea connection authenticates with a scoped personal access token and offers read,
deep-link, and (when the operator declares the token writable) pull-request capabilities.
Interrogation mirrors GitHub's file/settings heuristics against Gitea's GitHub-shaped REST
API (see ``detection.py``); writes are **human-triggered and PR-first** — a remediation
file delivered on a fresh ``hangar/<check>`` branch via an opened pull request, never a
push/force-push (Constitution II, FR-014). All Gitea host/URL math lives in ``client.py``,
so no platform string leaks into the core. Webhook ingest arrives in a later stage.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping

import httpx

from hangar.domain.models import Capability, ProviderConnection, RemediationKind, Repo
from hangar.providers.base import (
    CorrectionRequest,
    CorrectionResult,
    DiscoveredRepo,
    Discovery,
    RepoListing,
    WebhookEvent,
    WebhookPullRequest,
)
from hangar.providers.bots import is_bot_login, parse_provider_time, pr_kind
from hangar.providers.gitea.client import _FORBIDDEN, GiteaClient, gitea_web_base

# Files/config Hangar writes via PR for the writable PR-tier checks. Mostly the same paths as
# GitHub, but Gitea is a Renovate (not Dependabot) world, so the update-bot remediation writes
# a ``renovate.json`` — and CODEOWNERS/templates use Gitea's ``.gitea/`` location. Each path is
# also a candidate in ``detection._FILE_CHECKS`` so the opened PR actually clears the finding.
_PR_FILES = {
    "license": "LICENSE",
    "security_md": "SECURITY.md",
    "codeowners": ".gitea/CODEOWNERS",
    "templates": ".gitea/ISSUE_TEMPLATE/bug_report.md",
    "dependabot_updates": "renovate.json",
    "cooldown": "renovate.json",
    "release_please": "release-please-config.json",
}


class GiteaAdapter:
    provider_type = "gitea"
    default_auth_mode = "Scoped token"

    def declared_capabilities(self) -> set[Capability]:
        # ``read_alerts`` is intentionally absent: OSS Gitea has no vulnerability-alert feed,
        # so the alert checks honestly resolve to ``unknown`` (Constitution VIII). ``open_pull
        # _request`` is offered (granted only on a writable connection) so PR-tier checks
        # remediate via a real PR; ``write_settings`` is not — none of the settings-patch
        # checks (e.g. Dependabot alerts) has a Gitea API, so those degrade to deep-link.
        return {
            Capability.read_settings,
            Capability.read_files,
            Capability.deep_link,
            Capability.open_pull_request,
            Capability.subscribe_webhooks,
        }

    def _client(self, connection: ProviderConnection) -> GiteaClient:
        from hangar.config import get_settings

        return GiteaClient(connection, timeout=get_settings().github_http_timeout_seconds)

    _LISTING_PAGE_SIZE = 50

    async def discover_repos(self, connection: ProviderConnection) -> Discovery:
        """Discover every repo in scope, paginated to ``discovery_max_repos`` (spec 006).

        Org listing first, the user's when the owner is not an org (404). As with GitHub, a
        listing reached only because the org endpoint was *forbidden* is not authoritative,
        a later page that fails or reaching the cap makes the listing partial, and 403 on
        both endpoints raises (undeterminable, not empty).
        """
        from hangar.config import get_settings

        cap = get_settings().discovery_max_repos
        owner = connection.owner
        async with self._client(connection) as client:
            result = await self._discover_from(client, f"/orgs/{owner}/repos", cap)
            authoritative = result is not _FORBIDDEN
            if not isinstance(result, tuple):
                result = await self._discover_from(client, f"/users/{owner}/repos", cap)
        if result is _FORBIDDEN:
            raise RuntimeError(
                f"Gitea connection '{connection.id}' cannot list repos for owner "
                f"'{owner}' (403 on both the org and user endpoints); "
                "check the token scope."
            )
        if not isinstance(result, tuple):
            return Discovery([], complete=False)  # no such owner: never prune on it
        objects: list[dict] = result[0]
        complete: bool = result[1]
        repos = [
            DiscoveredRepo(
                name=o["name"],
                provider_id=str(o["id"]) if o.get("id") is not None else None,
                archived=bool(o.get("archived")),
                private=bool(o.get("private")),
            )
            for o in objects
            if o.get("name")
        ]
        return Discovery(repos, complete=complete and authoritative)

    async def _discover_from(self, client: GiteaClient, path: str, cap: int) -> object:
        """Page through one listing endpoint: ``(objects, complete)`` or the first page's
        sentinel. A failure on a later page yields a partial listing; on the first, raises."""
        objects: list[dict] = []
        page = 1
        while True:
            try:
                data = await client.get(path, {"limit": self._LISTING_PAGE_SIZE, "page": page})
            except httpx.HTTPError:
                if page == 1:
                    raise
                return objects, False
            if not isinstance(data, list):
                return data if page == 1 else (objects, False)
            objects.extend(d for d in data if isinstance(d, dict))
            if len(objects) >= cap:
                more = len(objects) > cap or len(data) == self._LISTING_PAGE_SIZE
                return objects[:cap], not more
            if len(data) < self._LISTING_PAGE_SIZE:
                return objects, True
            page += 1

    async def list_repos(self, connection: ProviderConnection) -> list[str]:
        return [r.name for r in (await self.discover_repos(connection)).repos]

    async def list_repo_listings(self, connection: ProviderConnection) -> list[RepoListing]:
        return [
            RepoListing(name=r.name, private=r.private)
            for r in (await self.discover_repos(connection)).repos
        ]

    async def interrogate(
        self, connection: ProviderConnection, repo_ref: str, *, previous: Repo | None = None
    ) -> Repo | None:
        from hangar.providers.gitea.detection import interrogate_repo

        async with self._client(connection) as client:
            return await interrogate_repo(client, connection, repo_ref, previous)

    def deep_link(self, connection: ProviderConnection, repo: Repo, check_id: str) -> str:
        anchor = {
            "branch_protection": "/settings/branches",
            "conventional": "/settings/branches",
            "signed_commits": "/settings/branches",
        }.get(check_id, "")
        return f"{gitea_web_base(connection.base_url)}/{connection.owner}/{repo.id}{anchor}"

    def pr_url(self, connection: ProviderConnection, repo: Repo, pr_number: int | None) -> str:
        web = gitea_web_base(connection.base_url)
        return f"{web}/{connection.owner}/{repo.id}/pulls/{pr_number}"

    async def correct(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        """Apply a human-triggered correction. PR-first; NEVER a push/force-push.

        The remediation service resolves the kind from the connection's granted tiers, so a
        read-only connection (no ``open_pull_request``) never reaches ``config_pr`` here — it
        sends ``deep_link`` instead (FR-018).
        """
        if request.kind is RemediationKind.deep_link:
            url = self.deep_link(connection, request.repo, request.check_id)
            return CorrectionResult(applied=True, deep_link_url=url, summary="Opened in Gitea")
        if request.kind is RemediationKind.report:
            return CorrectionResult(applied=True, summary="Reported")
        if request.kind is RemediationKind.config_pr:
            return await self._open_pr(connection, request)
        if request.kind is RemediationKind.settings_patch:
            # No Gitea settings-patch remediation exists (the patch-tier checks are GitHub-only),
            # and ``write_settings`` is never granted, so the service never sends this. Refuse
            # rather than fake a converged setting (fail-closed, Constitution VIII).
            raise ValueError(
                f"no settings-patch remediation for Gitea check '{request.check_id}'"
            )
        raise ValueError(f"unknown remediation kind: {request.kind}")

    async def _open_pr(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        owner, repo = connection.owner, request.repo.id
        branch = f"hangar/{request.check_id}"
        base = request.repo.default_branch

        async with self._client(connection) as client:
            # Idempotency: surface an existing open Hangar PR for this (repo, check) rather
            # than opening a duplicate (FR-015). Gitea's pulls list carries each PR's head ref.
            existing = await client.get(
                f"/repos/{owner}/{repo}/pulls", {"state": "open", "limit": 50}
            )
            if isinstance(existing, list):
                for pr in existing:
                    if (pr.get("head") or {}).get("ref") == branch:
                        return CorrectionResult(
                            applied=True, pr_url=pr.get("html_url"), pr_number=pr.get("number"),
                            idempotent_hit=True, summary=f"PR #{pr.get('number')} already open",
                        )

            # Create a fresh branch off the default branch and commit the remediation file
            # onto it, then open a PR. The default branch is never written to directly.
            await client.post(
                f"/repos/{owner}/{repo}/branches",
                {"new_branch_name": branch, "old_branch_name": base},
            )
            path = _PR_FILES.get(request.check_id, f".gitea/hangar-{request.check_id}.md")
            content = base64.b64encode(
                f"# {request.check_label}\n\nAdded by Hangar to remediate "
                f"`{request.check_id}`.\n".encode()
            ).decode()
            await client.post(
                f"/repos/{owner}/{repo}/contents/{path}",
                {"content": content, "message": f"chore: {request.check_label} (via Hangar)",
                 "branch": branch},
            )
            pr = await client.post(
                f"/repos/{owner}/{repo}/pulls",
                {"title": f"{request.check_label} (via Hangar)", "head": branch, "base": base,
                 "body": "Opened by Hangar — review and merge to remediate this finding."},
            )
        return CorrectionResult(
            applied=True, pr_url=pr.get("html_url"), pr_number=pr.get("number"),
            summary=f"PR #{pr.get('number')} opened",
        )

    async def subscribe(self, connection: ProviderConnection) -> None:
        # Hangar verifies/parses inbound Gitea webhooks (below) but does not auto-register
        # them; the operator points the repo/org webhook at /api/v1/webhooks/<connection_id>
        # with the connection's secret. No-op, mirroring the GitHub adapter.
        return None

    # --------------------------------------------------------------- webhooks
    def verify_webhook(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        """Verify Gitea's ``X-Gitea-Signature`` HMAC (constant-time, fail-closed).

        Unlike GitHub's ``X-Hub-Signature-256: sha256=<hex>``, Gitea sends a **raw hex**
        HMAC-SHA256 digest with no algorithm prefix. A missing header or secret rejects.
        """
        h = {k.lower(): v for k, v in headers.items()}
        sig = h.get("x-gitea-signature")
        if not sig or not secret:
            return False
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent | None:
        """Normalize a Gitea event (``X-Gitea-Event`` + payload) into a WebhookEvent."""
        h = {k.lower(): v for k, v in headers.items()}
        event = h.get("x-gitea-event", "")
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return None
        repo_name = (payload.get("repository") or {}).get("name")
        if not repo_name:
            return None
        if event == "status":
            # A commit-status event carries the combined state for the head commit. Only a
            # commit on the DEFAULT branch speaks for the snapshot's CI status; anything else
            # (or an undeterminable branch) is left to the next poll.
            default_branch = (payload.get("repository") or {}).get("default_branch")
            branches = {
                b.get("name") for b in payload.get("branches") or [] if isinstance(b, dict)
            }
            if not default_branch or default_branch not in branches:
                return None
            state = payload.get("state")
            at = parse_provider_time(payload.get("updated_at") or payload.get("created_at"))
            if state == "success":
                return WebhookEvent(repo_name, ci_status="pass", event_at=at)
            if state in ("failure", "error"):
                return WebhookEvent(repo_name, ci_status="fail", event_at=at)
            return None
        if event == "pull_request":
            action = payload.get("action")
            pr = payload.get("pull_request") or {}
            number = pr.get("number")
            if action in ("opened", "reopened", "closed") and isinstance(number, int):
                login = (pr.get("user") or {}).get("login")
                return WebhookEvent(
                    repo_name,
                    pr_number=number,
                    pr_open=action != "closed",
                    pr_is_bot=is_bot_login(login),
                    event_at=parse_provider_time(pr.get("updated_at")),
                    pr=WebhookPullRequest(
                        number=number,
                        title=pr.get("title") or "",
                        url=pr.get("html_url"),
                        kind=pr_kind(login),
                        created_at=pr.get("created_at"),
                        draft=bool(pr.get("draft")),
                    ),
                )
            return None
        return None
