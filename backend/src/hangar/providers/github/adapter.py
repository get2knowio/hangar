"""GitHub adapter — the MVP ``RepoProvider`` (Constitution I, research.md §1–2).

Auth is a **GitHub App** installation per connection: ``githubkit``'s
``AppInstallationAuthStrategy`` signs a short-lived JWT with the App private key and
exchanges it for an installation access token (minted, cached and refreshed by
githubkit), giving least-privilege per-connection scopes. A PAT/token connection uses
``TokenAuthStrategy``. There is no anonymous fallback — the adapter raises if no
credential is attached.

Reads are **real conditional requests**: each resource is fetched with
``If-None-Match`` from a per-connection ETag store; a ``304 Not Modified`` skips the
re-download and tells the poller the snapshot is unchanged (SC-010, Constitution VI).
Writes are **human-triggered, PR-first** — settings via a scoped PATCH, content via an
opened pull request, **never a push/force-push** (Constitution II, FR-014).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from hangar.domain.models import (
    Capability,
    ProviderConnection,
    RemediationKind,
    Repo,
)
from hangar.providers.base import (
    CorrectionRequest,
    CorrectionResult,
    DiscoveredRepo,
    Discovery,
    ProviderRateLimited,
    QuotaState,
    RepoListing,
    WebhookEvent,
    WebhookPullRequest,
    count_not_modified,
    count_request,
    quota_from_headers,
)
from hangar.providers.tree import BoundedCache, TreeIndex

if TYPE_CHECKING:
    from githubkit import (
        AppInstallationAuthStrategy,
        GitHub,
        TokenAuthStrategy,
    )
    from githubkit.exception import GitHubException
    from githubkit.retry import RetryChainDecision
    from githubkit.typing import RetryOption

# Retry policy for the githubkit client (spec 006 FR-018 — bounded). A rate-limit /
# secondary (concurrency) limit is retried in-request only when GitHub asks to wait at most
# _MAX_RATE_LIMIT_WAIT and at most twice; a longer wait (a primary quota reset can be an hour
# away) is NOT slept through — the call fails at once and the adapter raises
# ProviderRateLimited so the poller stops that connection's cycle and backs off until the
# reset. A transient 5xx is retried at most twice. Nothing here can stall a cycle for long.
_RETRY: RetryChainDecision | None = None
_MAX_RATE_LIMIT_WAIT_SECONDS = 60.0
_MAX_RATE_LIMIT_RETRIES = 2
_MAX_SERVER_ERROR_RETRIES = 2


class _BoundedRateLimitRetry:
    """Retry a rate-limit response only for a short wait, a bounded number of times."""

    def __init__(self, max_retry: int, max_wait_seconds: float) -> None:
        self.max_retry = max_retry
        self.max_wait_seconds = max_wait_seconds

    def __call__(self, exc: GitHubException, retry_count: int) -> RetryOption:
        from githubkit.exception import RateLimitExceeded
        from githubkit.typing import RetryOption

        if (
            retry_count < self.max_retry
            and isinstance(exc, RateLimitExceeded)
            and exc.retry_after.total_seconds() <= self.max_wait_seconds
        ):
            return RetryOption(True, exc.retry_after)
        return RetryOption(False)


def _retry_policy() -> RetryChainDecision:
    """Lazily build (and cache) the retry chain so importing the adapter doesn't import
    githubkit at module load — its imports are deferred everywhere else here too."""
    global _RETRY
    if _RETRY is None:
        from githubkit.retry import RetryChainDecision, RetryServerError

        _RETRY = RetryChainDecision(
            _BoundedRateLimitRetry(_MAX_RATE_LIMIT_RETRIES, _MAX_RATE_LIMIT_WAIT_SECONDS),
            RetryServerError(max_retry=_MAX_SERVER_ERROR_RETRIES),
        )
    return _RETRY


def rate_limited_from(exc: Exception) -> ProviderRateLimited | None:
    """Translate githubkit's rate-limit exception into the neutral ProviderRateLimited.

    githubkit's ``RateLimitExceeded`` is a ``RequestFailed`` with status 403/429, so callers
    MUST check this before mapping a 403 to "forbidden" — otherwise an exhausted quota is
    recorded as a ``missing_permission`` determination over the last good snapshot (R1).
    """
    from githubkit.exception import RateLimitExceeded, RequestFailed

    if isinstance(exc, RateLimitExceeded):
        return ProviderRateLimited(
            f"GitHub rate limit: {type(exc).__name__}",
            retry_after_seconds=exc.retry_after.total_seconds(),
        )
    if isinstance(exc, RequestFailed) and exc.response.status_code == 429:
        return ProviderRateLimited("GitHub rate limit: 429")
    return None


# ----------------------------------------------------------------- host derivation
# All GitHub-host math lives here (the provider seam). The domain carries only an opaque
# ``base_url`` (the browser host); these turn it into the API base and UI path prefixes for
# github.com, GHEC (incl. data-residency ``*.ghe.com``) and GHES — so multi-host support
# never leaks a platform branch into the core (Constitution I).
_DOTCOM_HOSTS = {"github.com", "www.github.com"}


def github_web_base(base_url: str | None) -> str:
    """The browser host with no trailing slash (defaults to github.com)."""
    return (base_url or "https://github.com").rstrip("/")


def github_api_base(base_url: str | None) -> str:
    """Derive the REST API base from the browser host:

    - ``github.com``        → ``https://api.github.com``
    - ``<tenant>.ghe.com``  → ``https://api.<tenant>.ghe.com``  (GHEC data residency)
    - ``<host>`` (GHES)     → ``https://<host>/api/v3``
    """
    web = github_web_base(base_url)
    parsed = urlsplit(web)
    host = parsed.netloc
    if host in _DOTCOM_HOSTS:
        return "https://api.github.com"
    if host.endswith(".ghe.com"):
        return f"{parsed.scheme}://api.{host}"
    return f"{web}/api/v3"


def github_install_prefix(base_url: str | None) -> str:
    """App-install path prefix: github.com/GHEC use ``/apps``; GHES uses ``/github-apps``."""
    host = urlsplit(github_web_base(base_url)).netloc
    if host in _DOTCOM_HOSTS or host.endswith(".ghe.com"):
        return "/apps"
    return "/github-apps"


def github_app_delete_url(base_url: str | None, slug: str) -> str:
    """Deep link to an owned App's Advanced settings — where the owner-only *Delete* button
    lives. GitHub exposes no API to delete a GitHub App you own (only uninstalling
    *installations* is programmatic), so removing the App's last connection hands the operator
    this link to finish by hand. Same ``/settings/apps/<slug>/advanced`` path on github.com/GHES.
    """
    return f"{github_web_base(base_url)}/settings/apps/{slug}/advanced"


# Files/config Hangar writes via PR for the writable PR-tier checks (research.md §9).
_PR_FILES = {
    "license": "LICENSE",
    "security_md": "SECURITY.md",
    "codeowners": ".github/CODEOWNERS",
    "templates": ".github/ISSUE_TEMPLATE/bug_report.md",
    "contributing": "CONTRIBUTING.md",
    "dependabot_updates": ".github/dependabot.yml",
    "cooldown": ".github/dependabot.yml",
    "release_please": "release-please-config.json",
}


class GitHubAdapter:
    """Concrete adapter. Holds a per-connection ETag store across poll cycles."""

    provider_type = "github"
    base_url = "https://github.com"
    # Default human label for a GitHub connection's auth mode (provider-owned so the
    # provider-neutral connections service never branches on the platform name).
    default_auth_mode = "GitHub App"

    def __init__(self) -> None:
        # (connection_id, resource_path) -> ETag, persisted for the process lifetime so
        # the long-lived poller issues genuine conditional requests across cycles.
        self._etags: dict[tuple[str, str], str] = {}
        # (connection_id, listing path, page) -> (ETag, body): a revalidated (304) listing
        # page is reused verbatim, so an unchanged listing stays authoritative (spec 006 R5)
        # — the 304 suppresses re-reading exactly the page it covers (Constitution VI).
        self._listing_pages: dict[tuple[str, str, int], tuple[str, list]] = {}
        # (connection_id, path, params) -> (ETag, projected body) for the per-repo reads made
        # conditional by issue #226. Only the fields detection uses are kept (``project``), so
        # a revalidated (304) read is answered from memory without a re-download. Bounded LRU.
        self._bodies: OrderedDict[tuple[str, str, tuple], tuple[str, Any, str | None]] = (
            OrderedDict()
        )
        # connection_id -> the quota the provider last reported on any response (#226).
        self._quota: dict[str, QuotaState] = {}
        # (connection_id, repo) -> (commit SHA, tree index) for the default-branch tree, and
        # (connection_id, blob SHA) -> decoded text. Both are content-addressed, so an entry is
        # valid for as long as the SHA it is keyed by: an unchanged head costs no tree read and
        # an unchanged file costs no content read. Bounded LRU, connection-scoped.
        self.trees: BoundedCache[tuple[str, str], tuple[str, TreeIndex]] = BoundedCache(
            _TREE_CACHE_MAX
        )
        self.blobs: BoundedCache[tuple[str, str], tuple[str | None]] = BoundedCache(_BLOB_CACHE_MAX)

    def declared_capabilities(self) -> set[Capability]:
        return {
            Capability.read_settings,
            Capability.read_files,
            Capability.read_alerts,
            Capability.read_org_policy,
            Capability.write_settings,
            Capability.open_pull_request,
            Capability.deep_link,
            Capability.subscribe_webhooks,
        }

    # ------------------------------------------------------------------ auth
    def _client(self, connection: ProviderConnection) -> GitHub:
        """Build an authenticated githubkit client (real GitHub App or token auth).

        Resilience (Constitution VI): a bounded per-request ``timeout`` so a hung GitHub
        connection can't stall the whole poll cycle; a ``LocalThrottler`` caps the burst of
        concurrent sub-requests one repo's interrogation fans out (avoids GitHub's secondary
        concurrency rate limit); and ``auto_retry`` backs off on a primary/secondary
        rate-limit (honoring ``Retry-After``) or a transient 5xx before giving up — a single
        exhausted repo then degrades to its last snapshot, never the whole cycle.

        http_cache is disabled because we manage conditional requests explicitly.
        """
        from githubkit import (
            AppInstallationAuthStrategy,
            GitHub,
            TokenAuthStrategy,
        )
        from githubkit.throttling import LocalThrottler

        from hangar.config import get_settings

        if not connection.token:
            raise RuntimeError(
                f"GitHub connection '{connection.id}' has no decrypted credential attached; "
                "cannot authenticate (call attach_credential before using the adapter)."
            )
        auth: AppInstallationAuthStrategy | TokenAuthStrategy
        has_app_id = connection.app_id is not None
        has_installation = connection.installation_id is not None
        if connection.app_id is not None and connection.installation_id is not None:
            auth = AppInstallationAuthStrategy(
                connection.app_id, connection.token, int(connection.installation_id)
            )
        elif has_app_id or has_installation:
            # A half-configured App would otherwise fall through to TokenAuthStrategy and
            # send the App private-key PEM as a bearer token. Fail closed with a clear error.
            raise RuntimeError(
                f"GitHub connection '{connection.id}' is a partial GitHub App config: "
                "both app_id and installation_id are required (or set neither for a token/PAT)."
            )
        else:
            auth = TokenAuthStrategy(connection.token)
        settings = get_settings()
        return GitHub(
            auth,
            # Per-connection API host: api.github.com for github.com, the data-residency
            # api.<tenant>.ghe.com for GHEC, or <host>/api/v3 for GHES (Constitution I).
            base_url=github_api_base(connection.base_url),
            http_cache=False,
            timeout=settings.github_http_timeout_seconds,
            throttler=LocalThrottler(max_concurrency=settings.github_max_concurrency),
            auto_retry=_retry_policy(),
        )

    def quota(self, connection: ProviderConnection) -> QuotaState | None:
        """The connection's request quota as GitHub last reported it (None before any reply)."""
        return self._quota.get(connection.id)

    def _note_quota(self, connection_id: str, headers: Any) -> None:
        if headers is None:
            return
        state = quota_from_headers(headers)
        if state is not None:
            self._quota[connection_id] = state

    # --------------------------------------------------- conditional requests
    async def _cached_get(
        self,
        gh: GitHub,
        connection_id: str,
        path: str,
        params: dict | None = None,
        *,
        project: Callable[[Any], Any] | None = None,
        empty_ok: bool = False,
    ) -> object:
        """GET ``path`` conditionally, answering a ``304`` from the remembered projection.

        Returns ``project(body)`` (the body itself when ``project`` is None) or a status
        sentinel, exactly like :meth:`_conditional_get`. The ETag and the projected body are
        remembered per ``(connection, path, params)``; the next read sends ``If-None-Match``
        and a ``304`` returns the remembered projection — the provider has said the resource
        is unchanged, so the value is the same one it would return (issue #226). A 404/403
        forgets the entry. A 304 with nothing remembered is re-read unconditionally.
        """
        value, _link = await self.cached_page(
            gh, connection_id, path, params, project=project, empty_ok=empty_ok
        )
        return value

    async def cached_page(
        self,
        gh: GitHub,
        connection_id: str,
        path: str,
        params: dict | None = None,
        *,
        project: Callable[[Any], Any] | None = None,
        empty_ok: bool = False,
    ) -> tuple[object, str | None]:
        """:meth:`_cached_get` that also returns the response's ``Link`` header (remembered
        with the body), for cursor-paginated endpoints."""
        key = (connection_id, path, tuple(sorted((params or {}).items())))
        cached = self._bodies.get(key)
        headers = {"If-None-Match": cached[0]} if cached is not None else {}
        resp = await self._send(gh, connection_id, path, params, headers, empty_ok=empty_ok)
        if isinstance(resp, _Sentinel):
            self._bodies.pop(key, None)
            return resp, None
        if resp.status_code == 304:
            if cached is not None:
                self._bodies.move_to_end(key)
                return cached[1], cached[2]
            resp = await self._send(gh, connection_id, path, params, {}, empty_ok=empty_ok)
            if isinstance(resp, _Sentinel):
                return resp, None
        if resp.status_code == 304:
            # A 304 to a read that sent no validator carries nothing to decide on: fail this
            # repo's read (its snapshot is kept) rather than inventing a body.
            raise RuntimeError(f"GitHub answered 304 to an unconditional GET {path}")
        if resp.status_code == 204:
            self._bodies.pop(key, None)
            return _NO_CONTENT, None
        body = resp.json()
        value = project(body) if project is not None else body
        link = resp.headers.get("link")
        if (etag := resp.headers.get("ETag")) is not None:
            self._bodies[key] = (etag, value, link)
            self._bodies.move_to_end(key)
            while len(self._bodies) > _BODY_CACHE_MAX:
                self._bodies.popitem(last=False)
        else:
            self._bodies.pop(key, None)
        return value, link

    async def _send(
        self,
        gh: GitHub,
        connection_id: str,
        path: str,
        params: dict | None,
        headers: dict,
        *,
        empty_ok: bool = False,
    ) -> Any:
        """Send one counted GET. Returns the response, or a sentinel for 404/403 (and 409
        when ``empty_ok``). Records the reported quota and counts a 304 as a revalidation."""
        from githubkit.exception import RequestFailed

        count_request()
        try:
            resp = await gh.arequest("GET", path, params=params, headers=headers)
        except RequestFailed as exc:
            self._note_quota(connection_id, getattr(exc.response, "headers", None))
            # An exhausted quota is not "forbidden": raise it so the snapshot is kept and the
            # connection backs off (spec 006 FR-009), never recorded as an unknown.
            if (limited := rate_limited_from(exc)) is not None:
                raise limited from exc
            # 404 = resource absent (e.g. a file/ruleset that doesn't exist).
            # 403 = readable repo but this resource/feature is unavailable to the token
            #       (GitHub Advanced Security off, narrower fine-grained scope) → unknown,
            #       NOT an exception that would abort the whole snapshot. 5xx propagates.
            if exc.response.status_code == 404:
                return _NOT_FOUND
            if exc.response.status_code == 403:
                return _FORBIDDEN
            # 409 on a commit/tree read = "Git Repository is empty" (only when the caller
            # asked for it; anywhere else a 409 is unexpected and propagates).
            if empty_ok and exc.response.status_code == 409:
                return _EMPTY
            raise
        self._note_quota(connection_id, resp.headers)
        if resp.status_code == 304:
            count_not_modified()
        return resp

    async def _conditional_get(
        self,
        gh: GitHub,
        connection_id: str,
        path: str,
        params: dict | None = None,
        *,
        conditional: bool = False,
        empty_ok: bool = False,
    ) -> object:
        """GET ``path``. Returns the JSON body, ``NOT_FOUND`` (404), or — only when
        ``conditional=True`` — ``NOT_MODIFIED`` (304); ``EMPTY`` (409) when ``empty_ok``.

        Conditional (``If-None-Match``) requests are used ONLY for the primary repo
        resource: its ETag changes on any push/metadata edit, so a 304 lets the caller
        reuse the repo-body-derived checks from the prior snapshot (SC-010). Sub-resources
        are fetched unconditionally so their value is always fresh (recomputed each poll).

        Returns the JSON body, or a sentinel: ``NOT_FOUND`` (404), ``FORBIDDEN`` (403 —
        feature disabled / insufficient fine-grained scope; the caller maps it to
        ``unknown``), or — only when ``conditional=True`` — ``NOT_MODIFIED`` (304).
        """
        key = (connection_id, path)
        headers = {}
        if conditional and (etag := self._etags.get(key)) is not None:
            headers["If-None-Match"] = etag
        resp = await self._send(gh, connection_id, path, params, headers, empty_ok=empty_ok)
        if isinstance(resp, _Sentinel):
            return resp  # a status sentinel
        if resp.status_code == 304:  # githubkit passes 304 through (not an error)
            return _NOT_MODIFIED
        if resp.status_code == 204:  # No Content (e.g. vulnerability-alerts = enabled)
            return _NO_CONTENT
        if conditional and (new_etag := resp.headers.get("ETag")) is not None:
            self._etags[key] = new_etag
        return resp.json()

    _LISTING_PAGE_SIZE = 100

    async def _listing_page(self, gh: GitHub, connection_id: str, path: str, page: int) -> object:
        """GET one listing page conditionally. Returns the list body (a cached body on a
        304), ``_NOT_FOUND`` / ``_FORBIDDEN``, or raises (5xx, transport, rate limit)."""
        key = (connection_id, path, page)
        cached = self._listing_pages.get(key)
        headers = {"If-None-Match": cached[0]} if cached is not None else {}
        resp = await self._send(
            gh,
            connection_id,
            path,
            {"per_page": self._LISTING_PAGE_SIZE, "page": page},
            headers,
        )
        if isinstance(resp, _Sentinel):
            return resp  # a status sentinel
        if resp.status_code == 304:
            if cached is None:  # a 304 we cannot act on: refetch unconditionally
                self._listing_pages.pop(key, None)
                return await self._listing_page_unconditional(gh, connection_id, path, page)
            return cached[1]
        body = _listing_fields(resp.json())
        if isinstance(body, list) and (etag := resp.headers.get("ETag")) is not None:
            self._listing_pages[key] = (etag, body)
        return body

    async def _listing_page_unconditional(
        self, gh: GitHub, connection_id: str, path: str, page: int
    ) -> object:
        count_request()
        resp = await gh.arequest(
            "GET", path, params={"per_page": self._LISTING_PAGE_SIZE, "page": page}
        )
        body = _listing_fields(resp.json())
        if isinstance(body, list) and (etag := resp.headers.get("ETag")) is not None:
            self._listing_pages[(connection_id, path, page)] = (etag, body)
        return body

    async def _discover_from(
        self, gh: GitHub, connection_id: str, path: str, cap: int
    ) -> object:
        """Page through one listing endpoint. Returns ``(objects, complete)`` or the first
        page's ``_NOT_FOUND`` / ``_FORBIDDEN`` sentinel.

        ``complete`` is False when a later page failed or the cap cut the listing short; a
        failure on the FIRST page propagates (discovery failed outright). A rate limit on any
        page raises ``ProviderRateLimited``.
        """
        from githubkit.exception import RequestFailed

        objects: list[dict] = []
        page = 1
        while True:
            try:
                data = await self._listing_page(gh, connection_id, path, page)
            except RequestFailed:
                if page == 1:
                    raise
                return objects, False  # a later page failed: what we have is partial
            if not isinstance(data, list):
                if page == 1:
                    return data
                return objects, False
            objects.extend(d for d in data if isinstance(d, dict))
            if len(objects) >= cap:
                more = len(objects) > cap or len(data) == self._LISTING_PAGE_SIZE
                return objects[:cap], not more
            if len(data) < self._LISTING_PAGE_SIZE:
                return objects, True
            page += 1

    async def discover_repos(self, connection: ProviderConnection) -> Discovery:
        """Discover every repo in scope, paginated to ``discovery_max_repos`` (spec 006).

        Org listing first; when the owner is not an org (404) the user listing is
        authoritative in its place. When the org listing is *forbidden* (403) the user
        endpoint still answers (it lists only public repos, even of an org), so its result is
        used for discovery but is NOT authoritative — a transient 403 must never prune every
        private repo. Forbidden on both endpoints raises (undeterminable, not empty); no such
        owner (404 on both) is an empty, non-authoritative listing.
        """
        from hangar.config import get_settings

        cap = get_settings().discovery_max_repos
        gh = self._client(connection)
        owner = connection.owner
        result = await self._discover_from(gh, connection.id, f"/orgs/{owner}/repos", cap)
        authoritative_fallback = True
        if result is _FORBIDDEN:
            authoritative_fallback = False
        if result is _NOT_FOUND or result is _FORBIDDEN:
            result = await self._discover_from(gh, connection.id, f"/users/{owner}/repos", cap)
            if result is _FORBIDDEN:
                raise RuntimeError(
                    f"GitHub connection '{connection.id}' cannot list repos for owner "
                    f"'{owner}' (403 on both the org and user endpoints); "
                    "check the token/installation scope."
                )
            if not isinstance(result, tuple):
                return Discovery([], complete=False)  # no such owner: never prune on it
        if not isinstance(result, tuple):  # pragma: no cover - sentinels handled above
            return Discovery([], complete=False)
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
        return Discovery(repos, complete=complete and authoritative_fallback)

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
        """Read a repo into a normalized snapshot.

        ``previous`` is the last cached snapshot (if any); on a primary-resource 304 its
        repo-body-derived checks are carried forward while volatile signals re-evaluate.
        """
        from hangar.providers.github.detection import interrogate_repo

        return await interrogate_repo(
            self, self._client(connection), connection, repo_ref, previous
        )

    # ----------------------------------------------------------------- writes
    def deep_link(self, connection: ProviderConnection, repo: Repo, check_id: str) -> str:
        anchor = {
            "two_fa": "/settings/security",
            "branch_protection": "/settings/branches",
            "signed_commits": "/settings/branches",
            "secret_scanning": "/settings/security_analysis",
            "code_scanning": "/security/code-scanning",
            "dep_review": "/settings/security_analysis",
            "conventional": "/settings/rules",
            "workflow_permissions": "/settings/actions",
            "actions_pinned_sha": "/settings/actions",
        }.get(check_id, "")
        return f"{github_web_base(connection.base_url)}/{connection.owner}/{repo.id}{anchor}"

    def pr_url(self, connection: ProviderConnection, repo: Repo, pr_number: int | None) -> str:
        web = github_web_base(connection.base_url)
        return f"{web}/{connection.owner}/{repo.id}/pull/{pr_number}"

    async def correct(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        """Apply a human-triggered correction. PR-first; settings via scoped PATCH.

        NEVER pushes to or force-pushes a branch: content changes are delivered
        exclusively as an opened pull request (Constitution II, FR-014).
        """
        if request.kind is RemediationKind.deep_link:
            url = self.deep_link(connection, request.repo, request.check_id)
            return CorrectionResult(applied=True, deep_link_url=url, summary="Opened in GitHub")
        if request.kind is RemediationKind.report:
            return CorrectionResult(applied=True, summary="Reported")
        if request.kind is RemediationKind.settings_patch:
            return await self._apply_settings(connection, request)
        if request.kind is RemediationKind.config_pr:
            return await self._open_pr(connection, request)
        raise ValueError(f"unknown remediation kind: {request.kind}")

    async def _apply_settings(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        gh = self._client(connection)
        owner, repo = connection.owner, request.repo.id
        if request.check_id == "dependabot_alerts":
            await gh.rest.repos.async_enable_vulnerability_alerts(owner=owner, repo=repo)
            return CorrectionResult(applied=True, summary="Dependabot alerts enabled")
        if request.check_id == "dependabot_security_updates":
            # GitHub gates security updates on the dependency graph + alerts, and enabling
            # alerts is idempotent, so do that first — otherwise this PATCH silently fails
            # to converge on a repo that has alerts off.
            await gh.rest.repos.async_enable_vulnerability_alerts(owner=owner, repo=repo)
            await gh.rest.repos.async_enable_automated_security_fixes(owner=owner, repo=repo)
            return CorrectionResult(applied=True, summary="Dependabot security updates enabled")
        # A settings PATCH must converge the finding. Anything not handled here would be a
        # silent no-op that falsely reports success, so refuse it (checks that Hangar
        # cannot auto-apply are modelled as link/report tiers, not settings_patch).
        raise ValueError(
            f"no settings-patch remediation implemented for check '{request.check_id}'"
        )

    async def _open_pr(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        gh = self._client(connection)
        owner, repo = connection.owner, request.repo.id
        branch = f"hangar/{request.check_id}"
        head = request.repo.default_branch

        # Idempotency: surface an existing open Hangar PR for this (repo, check) (FR-015).
        existing = await gh.rest.pulls.async_list(
            owner=owner, repo=repo, state="open", head=f"{owner}:{branch}"
        )
        if existing.parsed_data:
            # githubkit types parsed_data as Optional and mypy doesn't narrow the
            # property access on re-read; the truthiness guard above ensures it is a
            # non-empty list here.
            pr = existing.parsed_data[0]  # type: ignore[index]
            return CorrectionResult(
                applied=True, pr_url=pr.html_url, pr_number=pr.number, idempotent_hit=True,
                summary=f"PR #{pr.number} already open",
            )

        # Create a branch off the default branch and commit the remediation file, then
        # open a PR. No direct push to the default branch ever occurs.
        ref = await gh.rest.git.async_get_ref(owner=owner, repo=repo, ref=f"heads/{head}")
        await gh.rest.git.async_create_ref(
            owner=owner, repo=repo, ref=f"refs/heads/{branch}", sha=ref.parsed_data.object_.sha
        )
        path = _PR_FILES.get(request.check_id, f".github/hangar-{request.check_id}.md")
        body = base64.b64encode(
            f"# {request.check_label}\n\nAdded by Hangar to remediate `{request.check_id}`.\n".encode()
        ).decode()
        await gh.rest.repos.async_create_or_update_file_contents(
            owner=owner, repo=repo, path=path,
            message=f"chore: {request.check_label} (via Hangar)", content=body, branch=branch,
        )
        pr = await gh.rest.pulls.async_create(
            owner=owner, repo=repo, title=f"{request.check_label} (via Hangar)",
            head=branch, base=head,
            body="Opened by Hangar — review and merge to remediate this finding.",
        )
        return CorrectionResult(
            applied=True, pr_url=pr.parsed_data.html_url, pr_number=pr.parsed_data.number,
            summary=f"PR #{pr.parsed_data.number} opened",
        )

    async def subscribe(self, connection: ProviderConnection) -> None:
        return None

    # --------------------------------------------------------------- webhooks
    def verify_webhook(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        """Verify a GitHub ``X-Hub-Signature-256`` HMAC (constant-time)."""
        h = {k.lower(): v for k, v in headers.items()}
        sig = h.get("x-hub-signature-256")
        if not sig or not sig.startswith("sha256="):
            return False
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig.split("=", 1)[1])

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent | None:
        """Normalize a GitHub event (X-GitHub-Event + payload) into a WebhookEvent."""
        h = {k.lower(): v for k, v in headers.items()}
        event = h.get("x-github-event", "")
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return None
        repo_name = (payload.get("repository") or {}).get("name")
        if not repo_name:
            return None
        from hangar.providers.bots import is_bot_login, parse_provider_time, pr_kind

        if event in ("check_suite", "workflow_run"):
            run = payload.get(event) or {}
            # The snapshot's CI status is the DEFAULT branch's (detection reads
            # actions/runs?branch=<default>); a run on any other branch, or one whose branch
            # cannot be determined, says nothing about it and is left to the next poll.
            default_branch = (payload.get("repository") or {}).get("default_branch")
            if not default_branch or run.get("head_branch") != default_branch:
                return None
            conclusion = run.get("conclusion")
            # The run's own update time orders CI deliveries (spec 006 FR-021).
            at = parse_provider_time(run.get("updated_at"))
            if conclusion == "success":
                return WebhookEvent(repo_name, ci_status="pass", event_at=at)
            if conclusion == "failure":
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
                    # The PR's updated_at is its time for this change (closing updates it).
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
        # vulnerability/dependabot alert events: reconcile on the next poll (nothing to apply).
        return None


_LISTING_KEYS = ("name", "id", "archived", "private")


def _listing_fields(body: object) -> object:
    """Keep only what discovery reads from a listing page. The pages are cached in memory
    for conditional revalidation, and a full repo object is several KB: at the discovery cap
    that would be tens of MB per connection."""
    if not isinstance(body, list):
        return body
    return [
        {k: item.get(k) for k in _LISTING_KEYS} if isinstance(item, dict) else item
        for item in body
    ]


class _Sentinel:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.name}>"


_NOT_MODIFIED = _Sentinel("NOT_MODIFIED")
_NOT_FOUND = _Sentinel("NOT_FOUND")
_FORBIDDEN = _Sentinel("FORBIDDEN")
_NO_CONTENT = _Sentinel("NO_CONTENT")
_EMPTY = _Sentinel("EMPTY")  # 409 "Git Repository is empty" on a commit/tree read

# Bound on remembered (ETag, projected body) pairs across all connections (#226). Roughly ten
# conditional reads per repo, so this covers about 5,000 repos before the oldest are evicted;
# an evicted entry only costs one unconditional re-read.
_BODY_CACHE_MAX = 50_000
# One tree index per repo (a few paths each) and decoded workflow/config files.
_TREE_CACHE_MAX = 10_000
_BLOB_CACHE_MAX = 20_000
