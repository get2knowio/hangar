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
from datetime import UTC, datetime

import httpx

from hangar.domain.models import Capability, ProviderConnection, PrState, RemediationKind, Repo
from hangar.providers.base import (
    ContentUnsafe,
    CorrectionPlan,
    CorrectionRequest,
    CorrectionResult,
    DiscoveredRepo,
    Discovery,
    PullRequestStatus,
    RepoListing,
    WebhookEvent,
    WebhookPullRequest,
)
from hangar.providers.bots import is_bot_login, parse_provider_time, pr_kind
from hangar.providers.gitea.client import _FORBIDDEN, _NOT_FOUND, GiteaClient, gitea_web_base

# Files/config Hangar writes via PR for the writable PR-tier checks. Mostly the same paths as
# GitHub, but Gitea is a Renovate (not Dependabot) world, so the update-bot remediation writes
# a ``renovate.json`` — and CODEOWNERS/templates use Gitea's ``.gitea/`` location. Each path is
# also a candidate in ``detection._FILE_CHECKS`` so the opened PR actually clears the finding.
_PR_FILES = {
    "license": "LICENSE",
    "security_md": "SECURITY.md",
    "codeowners": ".gitea/CODEOWNERS",
    "templates": ".gitea/ISSUE_TEMPLATE/bug_report.md",
    "contributing": "CONTRIBUTING.md",
    "dependabot_updates": "renovate.json",
    "cooldown": "renovate.json",
    "release_please": "release-please-config.json",
}
# Update-bot configs the cooldown fix may edit, in the detector's order.
_COOLDOWN_CANDIDATES = (
    ".github/dependabot.yml",
    ".github/dependabot.yaml",
    "renovate.json",
    ".github/renovate.json",
    "renovate.json5",
    ".github/renovate.json5",
    ".renovaterc",
    ".renovaterc.json",
    ".renovaterc.json5",
)


class GiteaAdapter:
    provider_type = "gitea"
    default_auth_mode = "Scoped token"

    def __init__(self) -> None:
        from hangar.providers.gitea.detection import GiteaReadCache

        # Trees and file texts remembered by SHA across poll cycles (#226): connection-scoped,
        # content-addressed, bounded and memory-only.
        self.read_cache = GiteaReadCache()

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
            return await interrogate_repo(client, connection, repo_ref, previous, self.read_cache)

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

    # ------------------------------------------------------- spec 009 reads
    @staticmethod
    async def _file_at(
        client: GiteaClient, owner: str, repo: str, path: str, ref: str
    ) -> tuple[str, str] | None:
        body = await client.get(f"/repos/{owner}/{repo}/contents/{path}", {"ref": ref})
        if body is _NOT_FOUND:
            return None
        if not isinstance(body, dict):
            raise RuntimeError(f"{path} could not be read from Gitea")
        if body.get("type") != "file":
            raise ContentUnsafe(f"{path} exists but is not a regular file.")
        try:
            return base64.b64decode(body.get("content") or "").decode("utf-8"), str(body["sha"])
        except UnicodeDecodeError as exc:
            raise ContentUnsafe(f"{path} is not UTF-8 text.") from exc

    @staticmethod
    async def _branch_sha(client: GiteaClient, owner: str, repo: str, branch: str) -> str | None:
        body = await client.get(f"/repos/{owner}/{repo}/branches/{branch}")
        if not isinstance(body, dict):
            return None
        return str((body.get("commit") or {}).get("id") or "") or None

    @staticmethod
    async def _open_pr_for(
        client: GiteaClient, owner: str, repo: str, branch: str
    ) -> tuple[int, str] | None:
        existing = await client.get(f"/repos/{owner}/{repo}/pulls", {"state": "open", "limit": 50})
        if isinstance(existing, list):
            for pr in existing:
                if isinstance(pr, dict) and (pr.get("head") or {}).get("ref") == branch:
                    return int(pr["number"]), str(pr.get("html_url") or "")
        return None

    @staticmethod
    async def _was_merged(client: GiteaClient, owner: str, repo: str, branch: str) -> bool:
        """Whether a pull request from ``branch`` was ever merged."""
        closed = await client.get(f"/repos/{owner}/{repo}/pulls", {"state": "closed", "limit": 50})
        return isinstance(closed, list) and any(
            isinstance(pr, dict)
            and (pr.get("head") or {}).get("ref") == branch
            and (pr.get("merged") or pr.get("merged_at"))
            for pr in closed
        )

    async def _resolve_branch(
        self, client: GiteaClient, owner: str, repo: str, check_id: str, base_sha: str
    ) -> tuple[str, bool, tuple[int, str] | None]:
        """Same rule as GitHub (spec 009 D7): reuse a branch with commits of its own; replace a
        spent one with a branch named after the base revision. A server too old to compare
        keeps the canonical branch (reuse preserves edits; nothing is overwritten)."""
        canonical = f"hangar/{check_id}"
        if (pr := await self._open_pr_for(client, owner, repo, canonical)) is not None:
            return canonical, True, pr
        if await self._branch_sha(client, owner, repo, canonical) is None:
            return canonical, False, None
        # A branch whose PR was merged is spent even if it still looks ahead (squash merges).
        if not await self._was_merged(client, owner, repo, canonical):
            cmp = await client.get(f"/repos/{owner}/{repo}/compare/{base_sha}...{canonical}")
            if not isinstance(cmp, dict) or int(cmp.get("total_commits") or 0) > 0:
                return canonical, True, None
        alt = f"{canonical}-{base_sha[:7]}"
        if (pr := await self._open_pr_for(client, owner, repo, alt)) is not None:
            return alt, True, pr
        return alt, await self._branch_sha(client, owner, repo, alt) is not None, None

    async def plan_correction(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionPlan:
        from hangar.providers import remediation_content as rc

        if request.kind is RemediationKind.deep_link:
            return CorrectionPlan(
                check_id=request.check_id,
                kind=request.kind,
                deep_link_url=self.deep_link(connection, request.repo, request.check_id),
            )
        if request.kind is RemediationKind.report:
            return CorrectionPlan(check_id=request.check_id, kind=request.kind)
        if request.kind is not RemediationKind.config_pr:
            raise ValueError(f"no settings-patch remediation for Gitea check '{request.check_id}'")
        owner, repo = connection.owner, request.repo.id
        base = request.repo.default_branch
        async with self._client(connection) as client:
            base_sha = await self._branch_sha(client, owner, repo, base)
            if base_sha is None:
                raise ContentUnsafe(f"The default branch '{base}' could not be read.")
            found: tuple[str, str] | None = None
            if request.check_id == "cooldown":
                path = _PR_FILES["cooldown"]
                for candidate in _COOLDOWN_CANDIDATES:
                    if hit := await self._file_at(client, owner, repo, candidate, base_sha):
                        path, found = candidate, hit
                        break
            elif request.check_id in _PR_FILES:
                path = _PR_FILES[request.check_id]
                found = await self._file_at(client, owner, repo, path, base_sha)
            else:
                raise ValueError(f"no content correction for check '{request.check_id}'")
            before = found[0] if found else None
            content = rc.proposed_content(
                request.check_id,
                path,
                owner=owner,
                repo=repo,
                year=datetime.now(UTC).year,
                target=request.target,
                existing=before,
            )
            branch, exists, pr = await self._resolve_branch(
                client, owner, repo, request.check_id, base_sha
            )
        effects = rc.side_effects(request.check_id, path, existing=before is not None)
        if pr is not None:
            effects.insert(
                0,
                f"Pull request #{pr[0]} is already open for this fix; Hangar "
                "will show it and write nothing new.",
            )
        elif exists:
            effects.insert(
                0,
                f"The review branch '{branch}' already exists and is reused as "
                "is: a file already on it is not overwritten, so edits made "
                "there are kept.",
            )
        return CorrectionPlan(
            check_id=request.check_id,
            kind=request.kind,
            path=path,
            base_branch=base,
            base_revision=base_sha,
            branch=branch,
            title=rc.pr_title(request.check_label),
            body=rc.pr_body(request.check_label, path, effects),
            existing=before is not None,
            content=content,
            diff=rc.unified_diff(path, before, content),
            side_effects=effects,
            existing_pr_number=pr[0] if pr else None,
            existing_pr_url=pr[1] if pr else None,
            branch_exists=exists,
        )

    async def pull_request_status(
        self, connection: ProviderConnection, repo: Repo, pr_number: int
    ) -> PullRequestStatus:
        async with self._client(connection) as client:
            body = await client.get(f"/repos/{connection.owner}/{repo.id}/pulls/{pr_number}")
        if not isinstance(body, dict):
            raise LookupError(f"pull request #{pr_number} was not found on Gitea")
        merged = bool(body.get("merged")) or bool(body.get("merged_at"))
        state = (
            PrState.merged
            if merged
            else (PrState.open if body.get("state") == "open" else PrState.closed)
        )
        return PullRequestStatus(
            number=pr_number,
            state=state,
            merged_at=parse_provider_time(body.get("merged_at")) if merged else None,
            merge_commit_sha=(body.get("merge_commit_sha") or None) if merged else None,
            url=body.get("html_url"),
        )

    async def _open_pr(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        """Deliver the plan as a PR from a review branch; same guarantees as GitHub: an open PR
        is reused, a reused branch keeps files already on it, and no ref is ever updated."""
        plan = request.plan or await self.plan_correction(connection, request)
        if plan.path is None or plan.content is None or plan.branch is None:
            raise ValueError("a content correction needs a path, content and branch")
        owner, repo = connection.owner, request.repo.id
        branch, base = plan.branch, request.repo.default_branch
        content = base64.b64encode(plan.content.encode()).decode()
        message = f"chore: {request.check_label} (via Hangar)"
        reused = False
        async with self._client(connection) as client:
            if (pr := await self._open_pr_for(client, owner, repo, branch)) is not None:
                return CorrectionResult(
                    applied=True,
                    pr_url=pr[1],
                    pr_number=pr[0],
                    idempotent_hit=True,
                    branch=branch,
                    summary=f"PR #{pr[0]} already open",
                )
            if await self._branch_sha(client, owner, repo, branch) is None:
                # A fresh branch off the default branch; the default branch is never written.
                await client.post(
                    f"/repos/{owner}/{repo}/branches",
                    {"new_branch_name": branch, "old_branch_name": base},
                )
                on_branch = await self._file_at(client, owner, repo, plan.path, branch)
                # Gitea cuts the branch from the base branch's CURRENT head, which may have
                # moved since the preview: never write content computed against another file.
                base_file = (
                    await self._file_at(client, owner, repo, plan.path, plan.base_revision)
                    if plan.existing and plan.base_revision
                    else None
                )
                if (on_branch is None) != (base_file is None) or (
                    on_branch is not None and base_file is not None and on_branch[0] != base_file[0]
                ):
                    raise ContentUnsafe(
                        f"{plan.path} changed on '{base}' since the preview; preview the fix "
                        "again. The review branch was created and is left for reuse."
                    )
                write = True
            else:
                on_branch = await self._file_at(client, owner, repo, plan.path, branch)
                base_file = (
                    await self._file_at(client, owner, repo, plan.path, plan.base_revision)
                    if plan.existing and plan.base_revision
                    else None
                )
                write = on_branch is None or (
                    base_file is not None and on_branch[0] == base_file[0]
                )
                reused = not write
            if write and on_branch is None:
                await client.post(
                    f"/repos/{owner}/{repo}/contents/{plan.path}",
                    {"content": content, "message": message, "branch": branch},
                )
            elif write and on_branch is not None:
                await client.put(
                    f"/repos/{owner}/{repo}/contents/{plan.path}",
                    {"content": content, "message": message, "branch": branch, "sha": on_branch[1]},
                )
            created = await client.post(
                f"/repos/{owner}/{repo}/pulls",
                {
                    "title": plan.title or f"{request.check_label} (via Hangar)",
                    "head": branch,
                    "base": base,
                    "body": plan.body or "",
                },
            )
        return CorrectionResult(
            applied=True,
            pr_url=created.get("html_url"),
            pr_number=created.get("number"),
            branch=branch,
            reused_branch=reused,
            summary=f"PR #{created.get('number')} opened",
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
