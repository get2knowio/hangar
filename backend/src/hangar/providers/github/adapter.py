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
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from hangar.domain.models import (
    Capability,
    ProviderConnection,
    PrState,
    RemediationKind,
    Repo,
)
from hangar.providers.base import (
    ContentUnsafe,
    CorrectionPlan,
    CorrectionRequest,
    CorrectionResult,
    DiscoveredRepo,
    Discovery,
    ProviderCredentialRejected,
    ProviderRateLimited,
    PullRequestStatus,
    QuotaState,
    RepoListing,
    SettingChange,
    WebhookEvent,
    WebhookPullRequest,
    count_not_modified,
    count_request,
    quota_from_headers,
)
from hangar.providers.bots import parse_provider_time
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


def credential_rejected_from(exc: Exception) -> ProviderCredentialRejected | None:
    """Translate a refused credential into the neutral ProviderCredentialRejected (spec 013).

    GitHub answers 401 ("Bad credentials") to an expired, revoked or malformed token. For a
    GitHub App, githubkit mints an installation token first; when that mint is refused
    (401 bad JWT/key, 403 suspended installation, 404 uninstalled) the App can no longer act
    for that installation. Both are the credential itself, not one unreadable resource — a
    plain 403/404 on a repo resource keeps its "unknown"/"absent" meaning.
    """
    import httpx
    from githubkit.exception import RequestError, RequestFailed

    # githubkit wraps a failure raised inside its auth flow (the installation-token mint) in a
    # plain RequestError whose cause is the mint's RequestFailed.
    if (
        isinstance(exc, RequestError)
        and not isinstance(exc, RequestFailed)
        and isinstance(exc.__cause__, RequestFailed)
    ):
        exc = exc.__cause__
    request: httpx.Request | None
    if isinstance(exc, RequestFailed):
        request, status = exc.request, exc.response.status_code
    elif isinstance(exc, httpx.HTTPStatusError):
        request, status = exc.request, exc.response.status_code
    else:
        return None
    if status == 401:
        return ProviderCredentialRejected(f"GitHub rejected the credential ({status})")
    path = request.url.path if request is not None else ""
    if path.endswith("/access_tokens") and status in (403, 404):
        return ProviderCredentialRejected(
            f"GitHub refused to mint an installation token ({status}): the App was "
            "uninstalled, suspended or its key revoked"
        )
    return None


def _remediation_error(exc: Exception) -> Exception | None:
    """The exception a remediation preview or write raises for a githubkit failure (#256).

    A rate limit is a quota condition, not a permission denial (spec 011 defers the target
    instead of reporting the grant as revoked); a refused credential (401, or a refused App
    token mint) is the connection's, named as such so the remediation, bulk and agent paths
    record it on the connection the way reads do. None: anything else propagates as is."""
    return rate_limited_from(exc) or credential_rejected_from(exc)


# ----------------------------------------------------------------- host derivation
# All GitHub-host math lives here (the provider seam). The domain carries only an opaque
# ``base_url`` (the browser host); these turn it into the API base and UI path prefixes for
# github.com, GHEC (incl. data-residency ``*.ghe.com``) and GHES — so multi-host support
# never leaks a platform branch into the core (Constitution I).
_DOTCOM_HOSTS = {"github.com", "www.github.com"}


_DEFAULT_PORTS = {"https": 443, "http": 80}


def github_web_base(base_url: str | None) -> str:
    """The browser host in one canonical spelling (defaults to github.com).

    Lower-case scheme and host, no default port (``:443`` for https, ``:80`` for http), no
    userinfo, query or fragment, no trailing slash — so ``https://GHE.example.com:443/`` and
    ``https://ghe.example.com`` name the same host everywhere a host is compared or used as a
    key (one App registration per host). Total: text that does not parse as a URL with a host
    is only stripped of trailing slashes; ingress refuses it with
    :func:`validated_github_web_base`. Values stored before this spelling existed are compared
    through this function on read, never rewritten.
    """
    raw = (base_url or "https://github.com").strip()
    parts = urlsplit(raw)
    try:
        port = parts.port
    except ValueError:
        return raw.rstrip("/")
    host = parts.hostname
    if not parts.scheme or not host:
        return raw.rstrip("/")
    scheme = parts.scheme.lower()
    if ":" in host:  # an IPv6 literal keeps its brackets
        host = f"[{host}]"
    netloc = host if port is None or _DEFAULT_PORTS.get(scheme) == port else f"{host}:{port}"
    return f"{scheme}://{netloc}{parts.path.rstrip('/')}"


def validated_github_web_base(base_url: str | None) -> str:
    """:func:`github_web_base` for a host an operator just typed; ``ValueError`` if unusable.

    Only ``http``/``https`` URLs naming a host are accepted, without userinfo, query or
    fragment — the same shape every other GitHub host in Hangar has (plain ``http`` stays
    allowed, as for a hand-made connection, for a lab GHES without TLS)."""
    raw = (base_url or "https://github.com").strip()
    parts = urlsplit(raw)
    try:
        parts.port  # noqa: B018 — raises on a malformed port
    except ValueError as exc:
        raise ValueError("The GitHub host has an invalid port.") from exc
    if parts.scheme.lower() not in _DEFAULT_PORTS or not parts.hostname:
        raise ValueError(
            "Enter the GitHub host as an https:// URL, e.g. https://github.com or "
            "https://ghe.example.com."
        )
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("The GitHub host must be a plain URL (no credentials, query or #).")
    return github_web_base(raw)


def same_github_host(url: str | None, base_url: str | None) -> bool:
    """Whether ``url`` is an http(s) URL on the browser host ``base_url`` names."""
    if not url:
        return False
    parts = urlsplit(url)
    if parts.scheme.lower() not in _DEFAULT_PORTS or not parts.netloc:
        return False
    web = urlsplit(github_web_base(base_url))
    return github_web_base(f"{parts.scheme}://{parts.netloc}") == f"{web.scheme}://{web.netloc}"


# githubkit caches an App's JWT (8 minutes) and its installation tokens in ONE process-wide
# store, keyed by the issuer (App ID) alone — never by the private key that signed them. A
# key Hangar has just been handed would then "work" by riding a token another key minted,
# and a rotated key would keep using the old key's tokens until they expire. Every App client
# Hangar builds therefore gets a token store of its own key: the same key keeps reusing its
# tokens across clients; a different key never sees them.
_APP_TOKEN_STORES_MAX = 64
_APP_TOKEN_STORES: BoundedCache[str, Any] = BoundedCache(_APP_TOKEN_STORES_MAX)


def app_token_store(issuer: str | int, private_key: str) -> Any:
    """The githubkit cache strategy for App tokens signed by exactly this key."""
    from githubkit.cache import MemCacheStrategy

    fingerprint = hashlib.sha256(f"{issuer}\0{private_key.strip()}".encode()).hexdigest()
    store = _APP_TOKEN_STORES.get(fingerprint)
    if store is None:
        store = MemCacheStrategy()
        _APP_TOKEN_STORES.put(fingerprint, store)
    return store


def clear_app_token_stores() -> None:
    """Drop every per-key App token store (tests; tokens are only ever re-minted)."""
    _APP_TOKEN_STORES.clear()


def github_app_client(
    issuer: str | int, private_key: str, api_base: str, *, isolated: bool = False
) -> GitHub:
    """A githubkit client authenticating as the App (an App JWT signed with ``private_key``).

    ``isolated`` gives it a token store of its own that nothing else shares — for VERIFYING a
    key someone has just supplied, which must be proved by a JWT that key signed right now."""
    from githubkit import AppAuthStrategy, GitHub
    from githubkit.cache import MemCacheStrategy

    return GitHub(
        AppAuthStrategy(str(issuer), private_key),
        base_url=api_base,
        http_cache=False,
        cache_strategy=MemCacheStrategy() if isolated else app_token_store(issuer, private_key),
    )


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


def github_app_settings_url(base_url: str | None, slug: str, org: str | None = None) -> str:
    """Deep link to a GitHub App's settings (General: App ID, Setup URL, private keys).

    An App owned by an organization lives under ``/organizations/<org>/settings/apps/<slug>``;
    one owned by a user under ``/settings/apps/<slug>``. Same paths on github.com, GHEC and GHES.
    """
    web = github_web_base(base_url)
    if org:
        return f"{web}/organizations/{org}/settings/apps/{slug}"
    return f"{web}/settings/apps/{slug}"


# Files/config Hangar writes via PR for the writable PR-tier checks (research.md §9). Every
# path is one this adapter's detector reads, and the content is rendered per format by
# ``providers.remediation_content`` (spec 009, #203).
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
# Update-bot configs the cooldown fix may edit, in the detector's order of preference.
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
        # (connection_id, repo) -> whether the repo is public and not a fork, as last read
        # from its full body. A 304 on the repo resource means that body (and so its
        # visibility) is unchanged, so the dependency-graph read (#110) can still tell
        # whether a 403 is decidable without re-downloading the repo.
        self._repo_public_source: dict[tuple[str, str], bool] = {}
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
        token_store: Any = None
        has_app_id = connection.app_id is not None
        has_installation = connection.installation_id is not None
        if connection.app_id is not None and connection.installation_id is not None:
            auth = AppInstallationAuthStrategy(
                connection.app_id, connection.token, int(connection.installation_id)
            )
            token_store = app_token_store(connection.app_id, connection.token)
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
            # App tokens are cached per signing key, never per App ID alone (see
            # ``app_token_store``); None (a token/PAT) keeps githubkit's default store.
            cache_strategy=token_store,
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
        forbidden_detail: bool = False,
        unprocessable_ok: bool = False,
    ) -> object:
        """GET ``path`` conditionally, answering a ``304`` from the remembered projection.

        Returns ``project(body)`` (the body itself when ``project`` is None) or a status
        sentinel, exactly like :meth:`_conditional_get`. The ETag and the projected body are
        remembered per ``(connection, path, params)``; the next read sends ``If-None-Match``
        and a ``304`` returns the remembered projection — the provider has said the resource
        is unchanged, so the value is the same one it would return (issue #226). A 404/403
        forgets the entry. A 304 with nothing remembered is re-read unconditionally.
        ``forbidden_detail`` answers a 403 with a :class:`_ForbiddenDetail` carrying GitHub's
        own message instead of the bare ``_FORBIDDEN`` (for a caller that must tell a
        feature-off refusal from a permission refusal, #110). ``unprocessable_ok`` answers a
        400/410/422 with ``_UNPROCESSABLE`` (an endpoint that documents those as "the feature
        is not available here") instead of raising, which would fail the whole repo's read.
        """
        value, _link = await self.cached_page(
            gh,
            connection_id,
            path,
            params,
            project=project,
            empty_ok=empty_ok,
            forbidden_detail=forbidden_detail,
            unprocessable_ok=unprocessable_ok,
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
        forbidden_detail: bool = False,
        unprocessable_ok: bool = False,
    ) -> tuple[object, str | None]:
        """:meth:`_cached_get` that also returns the response's ``Link`` header (remembered
        with the body), for cursor-paginated endpoints."""
        key = (connection_id, path, tuple(sorted((params or {}).items())))
        cached = self._bodies.get(key)
        headers = {"If-None-Match": cached[0]} if cached is not None else {}
        resp = await self._send(
            gh,
            connection_id,
            path,
            params,
            headers,
            empty_ok=empty_ok,
            forbidden_detail=forbidden_detail,
            unprocessable_ok=unprocessable_ok,
        )
        if isinstance(resp, _Sentinel):
            self._bodies.pop(key, None)
            return resp, None
        if resp.status_code == 304:
            if cached is not None:
                self._bodies.move_to_end(key)
                return cached[1], cached[2]
            resp = await self._send(
                gh,
                connection_id,
                path,
                params,
                {},
                empty_ok=empty_ok,
                forbidden_detail=forbidden_detail,
                unprocessable_ok=unprocessable_ok,
            )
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
        forbidden_detail: bool = False,
        unprocessable_ok: bool = False,
    ) -> Any:
        """Send one counted GET. Returns the response, or a sentinel for 404/403 (and 409
        when ``empty_ok``; 400/410/422 when ``unprocessable_ok``). Records the reported quota and counts a 304 as a revalidation.
        With ``forbidden_detail`` a 403 is a :class:`_ForbiddenDetail` carrying GitHub's
        message rather than the bare ``_FORBIDDEN``."""
        from githubkit.exception import RequestError, RequestFailed

        count_request()
        try:
            resp = await gh.arequest("GET", path, params=params, headers=headers)
        except RequestFailed as exc:
            self._note_quota(connection_id, getattr(exc.response, "headers", None))
            # An exhausted quota is not "forbidden": raise it so the snapshot is kept and the
            # connection backs off (spec 006 FR-009), never recorded as an unknown.
            if (limited := rate_limited_from(exc)) is not None:
                raise limited from exc
            # A refused credential (401, or a refused App token mint) is the connection's
            # problem, not this resource's: never degrade it to absent/unknown (spec 013).
            if (rejected := credential_rejected_from(exc)) is not None:
                raise rejected from exc
            # 404 = resource absent (e.g. a file/ruleset that doesn't exist).
            # 403 = readable repo but this resource/feature is unavailable to the token
            #       (GitHub Advanced Security off, narrower fine-grained scope) → unknown,
            #       NOT an exception that would abort the whole snapshot. 5xx propagates.
            if exc.response.status_code == 404:
                return _NOT_FOUND
            if exc.response.status_code == 403:
                if forbidden_detail:
                    return _ForbiddenDetail(_error_message(exc.response))
                return _FORBIDDEN
            # 409 on a commit/tree read = "Git Repository is empty" (only when the caller
            # asked for it; anywhere else a 409 is unexpected and propagates).
            if empty_ok and exc.response.status_code == 409:
                return _EMPTY
            # 400/410/422 on an endpoint that documents them as "not available here" (only
            # when the caller asked; anywhere else they propagate as before).
            if unprocessable_ok and exc.response.status_code in (400, 410, 422):
                return _UNPROCESSABLE
            raise
        except RequestError as exc:
            # A failure inside githubkit's auth flow (the App installation-token mint) arrives
            # wrapped; a refused mint is the credential, anything else propagates as before.
            if (rejected := credential_rejected_from(exc)) is not None:
                raise rejected from exc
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

    async def _discover_from(self, gh: GitHub, connection_id: str, path: str, cap: int) -> object:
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
        if connection.app_id is not None and connection.installation_id is not None:
            return await self._discover_installation(gh, connection, cap)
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

    async def _discover_installation(
        self, gh: GitHub, connection: ProviderConnection, cap: int
    ) -> Discovery:
        """A GitHub App connection's repos are exactly what its installation grants (spec 013).

        ``GET /installation/repositories`` is authoritative for that grant whether the
        installation covers all repositories or a selection: a repo granted later appears on
        the next sync, and one removed from the installation leaves on it. ``/orgs/{o}/repos``
        would also list every public repo of the org, including ones the App cannot read.
        """
        result = await self._discover_from(gh, connection.id, "/installation/repositories", cap)
        if not isinstance(result, tuple):
            raise RuntimeError(
                f"GitHub connection '{connection.id}' could not list its installation's "
                "repositories; check the App installation."
            )
        objects: list[dict] = result[0]
        return Discovery(
            [
                DiscoveredRepo(
                    name=o["name"],
                    provider_id=str(o["id"]) if o.get("id") is not None else None,
                    archived=bool(o.get("archived")),
                    private=bool(o.get("private")),
                )
                for o in objects
                if o.get("name")
            ],
            complete=result[1],
        )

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
            "dependency_graph": "/settings/security_analysis",
            "private_vulnerability_reporting": "/settings/security_analysis",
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
        """Apply a human-triggered correction. PR-first; settings via scoped writes.

        NEVER pushes to or force-pushes a branch, never updates or deletes a ref, never
        merges: content changes are delivered exclusively as an opened pull request from a
        review branch (Constitution II, FR-014).
        """
        from githubkit.exception import RequestError

        if request.kind is RemediationKind.deep_link:
            url = self.deep_link(connection, request.repo, request.check_id)
            return CorrectionResult(applied=True, deep_link_url=url, summary="Opened in GitHub")
        if request.kind is RemediationKind.report:
            return CorrectionResult(applied=True, summary="Reported")
        try:
            if request.kind is RemediationKind.settings_patch:
                return await self._apply_settings(connection, request)
            if request.kind is RemediationKind.config_pr:
                return await self._open_pr(connection, request)
        except RequestError as exc:
            if (named := _remediation_error(exc)) is not None:
                raise named from exc
            raise
        raise ValueError(f"unknown remediation kind: {request.kind}")

    # ------------------------------------------------------- spec 009 reads
    async def _read(self, gh: GitHub, path: str, params: dict | None = None) -> Any:
        """GET ``path`` for a remediation read. Returns the JSON body, ``None`` on 404, or
        ``_NO_CONTENT`` on 204; anything else (403, 5xx, transport) raises."""
        from githubkit.exception import RequestFailed

        count_request()
        try:
            resp = await gh.arequest("GET", path, params=params)
        except RequestFailed as exc:
            if (limited := rate_limited_from(exc)) is not None:
                raise limited from exc
            if exc.response.status_code == 404:
                return None
            raise
        if resp.status_code == 204:
            return _NO_CONTENT
        return resp.json()

    async def _file_at(
        self, gh: GitHub, owner: str, repo: str, path: str, ref: str
    ) -> tuple[str, str] | None:
        """``(text, blob sha)`` of ``path`` at ``ref``, or None when absent."""
        body = await self._read(gh, f"/repos/{owner}/{repo}/contents/{path}", {"ref": ref})
        if body is None:
            return None
        if not isinstance(body, dict) or body.get("type") != "file":
            raise ContentUnsafe(f"{path} exists but is not a regular file.")
        raw = base64.b64decode(body.get("content") or "")
        try:
            return raw.decode("utf-8"), str(body.get("sha"))
        except UnicodeDecodeError as exc:
            raise ContentUnsafe(f"{path} is not UTF-8 text.") from exc

    async def _branch_sha(self, gh: GitHub, owner: str, repo: str, branch: str) -> str | None:
        body = await self._read(gh, f"/repos/{owner}/{repo}/git/ref/heads/{branch}")
        if not isinstance(body, dict):
            return None
        return str((body.get("object") or {}).get("sha") or "") or None

    async def _open_pr_for(
        self, gh: GitHub, owner: str, repo: str, branch: str
    ) -> tuple[int, str] | None:
        body = await self._read(
            gh, f"/repos/{owner}/{repo}/pulls", {"state": "open", "head": f"{owner}:{branch}"}
        )
        if isinstance(body, list) and body and isinstance(body[0], dict):
            return int(body[0]["number"]), str(body[0].get("html_url") or "")
        return None

    async def _was_merged(self, gh: GitHub, owner: str, repo: str, branch: str) -> bool:
        """Whether a pull request from ``branch`` was ever merged."""
        body = await self._read(
            gh, f"/repos/{owner}/{repo}/pulls", {"state": "closed", "head": f"{owner}:{branch}"}
        )
        return isinstance(body, list) and any(
            isinstance(pr, dict) and pr.get("merged_at") for pr in body
        )

    async def _resolve_branch(
        self, gh: GitHub, owner: str, repo: str, check_id: str, base_sha: str
    ) -> tuple[str, bool, tuple[int, str] | None]:
        """Pick the review branch (spec 009 D7): ``(branch, exists, open PR or None)``.

        The canonical ``hangar/<check>`` branch is reused while it carries commits the base
        does not have (an open PR, a closed one, or a retry after a partial failure) — so a
        user's edits on it are kept. A canonical branch with nothing new (its PR merged, then
        the check drifted) is spent: a branch named after the base revision is used instead,
        which is deterministic, so retries at the same base converge on it.
        """
        canonical = f"hangar/{check_id}"
        if (pr := await self._open_pr_for(gh, owner, repo, canonical)) is not None:
            return canonical, True, pr
        if await self._branch_sha(gh, owner, repo, canonical) is None:
            return canonical, False, None
        # A branch whose PR was merged is spent even when it still looks "ahead": a squash or
        # rebase merge lands new commits, so the branch's own commits never reach the base.
        if not await self._was_merged(gh, owner, repo, canonical):
            cmp = await self._read(gh, f"/repos/{owner}/{repo}/compare/{base_sha}...{canonical}")
            if isinstance(cmp, dict) and int(cmp.get("ahead_by") or 0) > 0:
                return canonical, True, None
        alt = f"{canonical}-{base_sha[:7]}"
        if (pr := await self._open_pr_for(gh, owner, repo, alt)) is not None:
            return alt, True, pr
        return alt, await self._branch_sha(gh, owner, repo, alt) is not None, None

    async def _pr_target_path(
        self, gh: GitHub, owner: str, repo: str, check_id: str, base: str
    ) -> tuple[str, tuple[str, str] | None]:
        """The file a content fix writes, and its current content on the base branch."""
        if check_id == "cooldown":
            # Edit the update-bot config the repo actually has; create Dependabot's otherwise.
            for path in _COOLDOWN_CANDIDATES:
                found = await self._file_at(gh, owner, repo, path, base)
                if found is not None:
                    return path, found
            return _PR_FILES["cooldown"], None
        if check_id not in _PR_FILES:
            raise ValueError(f"no content correction for check '{check_id}'")
        path = _PR_FILES[check_id]
        return path, await self._file_at(gh, owner, repo, path, base)

    async def plan_correction(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionPlan:
        """The exact change a correction makes, read from GitHub at the base head (FR-006).

        A refused credential (401, or a refused App token mint) on any of its reads raises the
        neutral ProviderCredentialRejected, and a rate limit ProviderRateLimited, as
        :meth:`correct` does (#256), so the caller can tell either from an outage."""
        from githubkit.exception import RequestError

        try:
            return await self._plan_correction(connection, request)
        except RequestError as exc:
            if (named := _remediation_error(exc)) is not None:
                raise named from exc
            raise

    async def _plan_correction(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionPlan:
        from hangar.providers import remediation_content as rc

        repo_name = request.repo.id
        if request.kind is RemediationKind.deep_link:
            return CorrectionPlan(
                check_id=request.check_id,
                kind=request.kind,
                deep_link_url=self.deep_link(connection, request.repo, request.check_id),
            )
        if request.kind is RemediationKind.report:
            return CorrectionPlan(check_id=request.check_id, kind=request.kind)
        gh = self._client(connection)
        owner = connection.owner
        if request.kind is RemediationKind.settings_patch:
            return await self._plan_settings(gh, owner, repo_name, request)
        if request.kind is not RemediationKind.config_pr:
            raise ValueError(f"unknown remediation kind: {request.kind}")
        base = request.repo.default_branch
        base_sha = await self._branch_sha(gh, owner, repo_name, base)
        if base_sha is None:
            raise ContentUnsafe(f"The default branch '{base}' could not be read.")
        path, found = await self._pr_target_path(gh, owner, repo_name, request.check_id, base_sha)
        before = found[0] if found else None
        content = rc.proposed_content(
            request.check_id,
            path,
            owner=owner,
            repo=repo_name,
            year=datetime.now(UTC).year,
            target=request.target,
            existing=before,
        )
        branch, exists, pr = await self._resolve_branch(
            gh, owner, repo_name, request.check_id, base_sha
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

    async def _alerts_on(
        self, gh: GitHub, owner: str, repo: str, *, refusal_raises: bool = True
    ) -> bool | None:
        """Whether Dependabot alerts are on; None when it cannot be read.

        With ``refusal_raises`` (a preview) a refused credential is not an unreadable setting:
        it raises, so the plan is not built on a guess and the refusal is recorded (#256). The
        read-back after a write passes False: that write was accepted with the same credential,
        so the setting is reported unreadable and the result partial, never a failure that
        would hide a change already made."""
        import httpx
        from githubkit.exception import RequestFailed

        try:
            body = await self._read(gh, f"/repos/{owner}/{repo}/vulnerability-alerts")
        except (RequestFailed, ProviderRateLimited, httpx.HTTPError) as exc:
            if refusal_raises and (rejected := credential_rejected_from(exc)) is not None:
                raise rejected from exc
            # A read-back that cannot be made is unknown (None), never a guess.
            return None
        if body is _NO_CONTENT:
            return True
        return False if body is None else None

    async def _security_updates_on(
        self, gh: GitHub, owner: str, repo: str, *, refusal_raises: bool = True
    ) -> bool | None:
        """Whether Dependabot security updates are on; ``refusal_raises`` as for
        :meth:`_alerts_on`."""
        import httpx
        from githubkit.exception import RequestFailed

        try:
            body = await self._read(gh, f"/repos/{owner}/{repo}/automated-security-fixes")
        except (RequestFailed, ProviderRateLimited, httpx.HTTPError) as exc:
            if refusal_raises and (rejected := credential_rejected_from(exc)) is not None:
                raise rejected from exc
            return None
        if body is None:
            return False
        if isinstance(body, dict):
            return bool(body.get("enabled")) and not body.get("paused")
        return None

    async def _pvr_on(
        self, gh: GitHub, owner: str, repo: str, *, refusal_raises: bool = True
    ) -> bool | None:
        """Whether private vulnerability reporting is on; ``refusal_raises`` as for
        :meth:`_alerts_on`."""
        import httpx
        from githubkit.exception import RequestFailed

        try:
            body = await self._read(gh, f"/repos/{owner}/{repo}/private-vulnerability-reporting")
        except (RequestFailed, ProviderRateLimited, httpx.HTTPError) as exc:
            if refusal_raises and (rejected := credential_rejected_from(exc)) is not None:
                raise rejected from exc
            return None
        if isinstance(body, dict) and isinstance(body.get("enabled"), bool):
            return bool(body["enabled"])
        return None  # a 404 or an unexpected body: unreadable, never a guessed "off"

    async def _plan_settings(
        self, gh: GitHub, owner: str, repo: str, request: CorrectionRequest
    ) -> CorrectionPlan:
        from hangar.providers import remediation_content as rc

        if request.check_id not in rc.SETTINGS:
            raise ValueError(
                f"no settings-patch remediation implemented for check '{request.check_id}'"
            )
        readers = {
            "dependabot_alerts": self._alerts_on,
            "dependabot_security_updates": self._security_updates_on,
            "private_vulnerability_reporting": self._pvr_on,
        }
        return CorrectionPlan(
            check_id=request.check_id,
            kind=request.kind,
            settings=[
                SettingChange(name, label, await readers[name](gh, owner, repo), True)
                for name, label in rc.SETTINGS[request.check_id]
            ],
            side_effects=rc.settings_side_effects(request.check_id),
        )

    async def pull_request_status(
        self, connection: ProviderConnection, repo: Repo, pr_number: int
    ) -> PullRequestStatus:
        """Read one PR from GitHub: merge evidence (state, merge time, merge commit).

        A refused credential (401, or a refused App token mint) raises the neutral
        ProviderCredentialRejected, as the poller's reads do (#210), so the caller can tell
        it from an outage; ``_read`` itself is left as is for its other callers."""
        from githubkit.exception import RequestError

        gh = self._client(connection)
        try:
            body = await self._read(gh, f"/repos/{connection.owner}/{repo.id}/pulls/{pr_number}")
        except RequestError as exc:
            if (rejected := credential_rejected_from(exc)) is not None:
                raise rejected from exc
            raise
        if not isinstance(body, dict):
            raise LookupError(f"pull request #{pr_number} was not found on GitHub")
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

    # ------------------------------------------------------------- spec 009 writes
    async def _apply_settings(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        """Enable the setting(s), then read back EVERY one requested (spec 009 FR-010).

        Security updates enable alerts first (GitHub requires them). When a later write fails
        after an earlier one succeeded, the result is ``partial`` with each read-back value —
        never a success — and the provider error is not swallowed silently.
        """
        from githubkit.exception import RequestFailed

        gh = self._client(connection)
        owner, repo = connection.owner, request.repo.id
        if request.check_id == "private_vulnerability_reporting":
            return await self._apply_pvr(gh, owner, repo)
        if request.check_id not in ("dependabot_alerts", "dependabot_security_updates"):
            # A settings write that would not converge the finding is refused, never faked.
            raise ValueError(
                f"no settings-patch remediation implemented for check '{request.check_id}'"
            )
        errors: list[str] = []
        try:
            count_request()
            await gh.rest.repos.async_enable_vulnerability_alerts(owner=owner, repo=repo)
        except RequestFailed as exc:
            # A refused credential refuses every write that follows: nothing took effect.
            if request.check_id == "dependabot_alerts" or credential_rejected_from(exc) is not None:
                raise
            errors.append(f"enabling Dependabot alerts failed ({exc.response.status_code})")
        if request.check_id == "dependabot_security_updates":
            try:
                count_request()
                await gh.rest.repos.async_enable_automated_security_fixes(owner=owner, repo=repo)
            except RequestFailed as exc:
                if errors:  # nothing took effect at all
                    raise
                errors.append(
                    f"enabling Dependabot security updates failed ({exc.response.status_code})"
                )
        readback: dict[str, bool | None] = {
            "dependabot_alerts": await self._alerts_on(gh, owner, repo, refusal_raises=False)
        }
        if request.check_id == "dependabot_security_updates":
            readback["dependabot_security_updates"] = await self._security_updates_on(
                gh, owner, repo, refusal_raises=False
            )
        partial = bool(errors) or any(v is not True for v in readback.values())
        summary = (
            "; ".join(errors)
            if errors
            else (
                "Settings applied and read back"
                if not partial
                else "Settings did not all read back on"
            )
        )
        return CorrectionResult(applied=True, summary=summary, readback=readback, partial=partial)

    async def _apply_pvr(self, gh: GitHub, owner: str, repo: str) -> CorrectionResult:
        """Turn on private vulnerability reporting, then read it back (spec 009 FR-010).

        A refused write raises (a refused credential as ProviderCredentialRejected's source,
        #256/#272): nothing took effect. An accepted write whose read-back is not ``on`` is
        ``partial``, never a success."""
        count_request()
        await gh.rest.repos.async_enable_private_vulnerability_reporting(owner=owner, repo=repo)
        readback: dict[str, bool | None] = {
            "private_vulnerability_reporting": await self._pvr_on(
                gh, owner, repo, refusal_raises=False
            )
        }
        partial = readback["private_vulnerability_reporting"] is not True
        summary = (
            "Settings did not all read back on" if partial else "Settings applied and read back"
        )
        return CorrectionResult(applied=True, summary=summary, readback=readback, partial=partial)

    async def _open_pr(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        """Deliver the plan as a PR from a review branch (spec 009 D7).

        Idempotent: an open PR from the review branch is returned untouched. An existing
        review branch is reused as is — a file already on it is never overwritten, so edits
        made there survive a retry. A new branch is created from the base commit; no ref is
        ever updated, force-updated or deleted, and the default branch is never written.
        """
        plan = request.plan or await self.plan_correction(connection, request)
        if plan.path is None or plan.content is None or plan.branch is None:
            raise ValueError("a content correction needs a path, content and branch")
        gh = self._client(connection)
        owner, repo = connection.owner, request.repo.id
        branch = plan.branch
        if (pr := await self._open_pr_for(gh, owner, repo, branch)) is not None:
            return CorrectionResult(
                applied=True,
                pr_url=pr[1],
                pr_number=pr[0],
                idempotent_hit=True,
                branch=branch,
                summary=f"PR #{pr[0]} already open",
            )
        reused = False
        if await self._branch_sha(gh, owner, repo, branch) is None:
            if not plan.base_revision:
                raise ValueError("a new review branch needs the base revision")
            count_request()
            await gh.rest.git.async_create_ref(
                owner=owner, repo=repo, ref=f"refs/heads/{branch}", sha=plan.base_revision
            )
            on_branch = await self._file_at(gh, owner, repo, plan.path, branch)
            write = True
        else:
            on_branch = await self._file_at(gh, owner, repo, plan.path, branch)
            base_file = (
                await self._file_at(gh, owner, repo, plan.path, plan.base_revision)
                if plan.existing and plan.base_revision
                else None
            )
            # Write only when the branch does not already carry its own version of the file.
            write = on_branch is None or (base_file is not None and on_branch[0] == base_file[0])
            reused = not write
        if write:
            count_request()
            encoded = base64.b64encode(plan.content.encode()).decode()
            message = f"chore: {request.check_label} (via Hangar)"
            if on_branch is None:
                await gh.rest.repos.async_create_or_update_file_contents(
                    owner=owner,
                    repo=repo,
                    path=plan.path,
                    message=message,
                    content=encoded,
                    branch=branch,
                )
            else:
                # The file exists on the review branch as on the base (the cooldown edit):
                # GitHub requires the blob being replaced, so nothing is overwritten blindly.
                await gh.rest.repos.async_create_or_update_file_contents(
                    owner=owner,
                    repo=repo,
                    path=plan.path,
                    message=message,
                    content=encoded,
                    branch=branch,
                    sha=on_branch[1],
                )
        count_request()
        pr_resp = await gh.rest.pulls.async_create(
            owner=owner,
            repo=repo,
            title=plan.title or f"{request.check_label} (via Hangar)",
            head=branch,
            base=request.repo.default_branch,
            body=plan.body or "",
        )
        created = pr_resp.json()  # only number + html_url are used; no full-model parse
        number = int(created["number"])
        return CorrectionResult(
            applied=True,
            pr_url=str(created.get("html_url") or ""),
            pr_number=number,
            branch=branch,
            reused_branch=reused,
            summary=f"PR #{number} opened",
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
    if isinstance(body, dict) and isinstance(body.get("repositories"), list):
        # ``GET /installation/repositories`` wraps its page in an object.
        body = body["repositories"]
    if not isinstance(body, list):
        return body
    return [
        {k: item.get(k) for k in _LISTING_KEYS} if isinstance(item, dict) else item for item in body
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
_UNPROCESSABLE = _Sentinel("UNPROCESSABLE")  # 400/410/422 where the caller asked for it


class _ForbiddenDetail(_Sentinel):
    """A 403 that keeps GitHub's own error message, returned only to a caller that asked
    for it (``forbidden_detail=True``). The message is provider data classified inside the
    provider seam; it is never stored, logged into a finding, or shown to the operator."""

    def __init__(self, message: str) -> None:
        super().__init__("FORBIDDEN")
        self.message = message


def _error_message(response: Any) -> str:
    """The ``message`` of a GitHub error body, or ``""`` when there is none to read."""
    try:
        body = response.json()
    except ValueError:  # a non-JSON error body simply has no message
        return ""
    message = body.get("message") if isinstance(body, dict) else None
    return message if isinstance(message, str) else ""


# Bound on remembered (ETag, projected body) pairs across all connections (#226). Roughly ten
# conditional reads per repo, so this covers about 5,000 repos before the oldest are evicted;
# an evicted entry only costs one unconditional re-read.
_BODY_CACHE_MAX = 50_000
# One tree index per repo (a few paths each) and decoded workflow/config files.
_TREE_CACHE_MAX = 10_000
_BLOB_CACHE_MAX = 20_000
