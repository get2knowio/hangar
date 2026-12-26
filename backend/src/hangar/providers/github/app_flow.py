"""One-click "Connect with GitHub" — App **manifest + install** flow (#25).

Three browser-redirect GETs under ``/api/v1/providers/github/app`` that turn "create a
GitHub App + install it" into two clicks, capturing the App credentials and the
``installation_id`` automatically (no copy-paste):

1. ``/new``      — POST a generated **manifest** to ``{host}/settings/apps/new`` (or, when an
   App already exists for this host, jump straight to install).
2. ``/created``  — the manifest ``redirect_url``: exchange the one-time ``code`` for the App's
   credentials, persist the per-host registration, then redirect to GitHub's **install** page.
3. ``/installed``— the App ``setup_url``: resolve the installation's owner + repo selection and
   create the connection.

Multi-host: every GitHub URL is derived from the connection's ``base_url`` by the adapter
helpers, so github.com, GHEC (incl. data-residency ``*.ghe.com``) and GHES all work.

These routes sit **behind** the access-control middleware (the operator is already logged
into Hangar). CSRF is a single-use ``state`` carried in the signed session cookie — the same
pattern the OIDC callback relies on (Constitution III, fail-closed). All App secrets are
Fernet-encrypted at rest (FR-032); webhooks ship **off** (``hook_attributes.active=false``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from html import escape as html_escape
from typing import Literal
from urllib.parse import quote, urlsplit

import httpx
import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from hangar.api.deps import session_dep, settings_dep
from hangar.auth.forward_auth import current_actor
from hangar.config import Settings
from hangar.persistence import repositories as repo_store
from hangar.persistence.crypto import can_store, decrypt, encrypt
from hangar.persistence.models import ConnectionRow
from hangar.persistence.repositories import get_app_registration, upsert_app_registration
from hangar.providers.github.adapter import (
    github_api_base,
    github_app_delete_url,
    github_app_settings_url,
    github_install_prefix,
    github_web_base,
)
from hangar.providers.github.permissions import (
    manifest_permissions,
    write_capabilities_granted,
)
from hangar.services.audit import record_correction
from hangar.services.connections import (
    add_connection,
    reconnect_connection,
    remove_connection,
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/providers/github/app", tags=["providers"])

# Transient flow state lives under this session key (signed cookie via SessionMiddleware).
_SESSION_KEY = "gh_app_flow"
# The auth-mode label one-click connections carry (also how reconnect recognizes them).
_AUTH_MODE = "GitHub App"


def _instance_base_url(request: Request, settings: Settings) -> str:
    """The instance's browser-visible base URL for the manifest callback URLs.

    Explicit ``HANGAR_BASE_URL`` wins (recommended behind a proxy); else derive from the
    request (honors forwarded headers when uvicorn runs with ``--proxy-headers``). LAN/VPN
    URLs are valid — these are browser redirects; GitHub never connects inbound.
    """
    if settings.base_url:
        return settings.base_url.rstrip("/")
    return str(request.base_url).rstrip("/")


def _manifest_permissions(writable: bool) -> dict[str, str]:
    """GitHub App permissions for the checks Hangar evaluates (provider-owned mapping).

    Derived from the signal table in :mod:`hangar.providers.github.permissions`, which covers
    the 35-check catalog: a read-only connection asks for exactly the read set its checks need; a writable one adds exactly the
    write grants its remediations need (least privilege, spec 013 FR-005).
    """
    return manifest_permissions(writable)


# GitHub App names are GLOBALLY unique across a GitHub host and at most 34 characters long.
APP_NAME_MAX = 34
_SUFFIX_LEN = 6


def legacy_app_name(instance_base: str) -> str:
    """The default App name Hangar used up to 0.5.1: ``Hangar (<instance host[:port]>)``.

    Every install on the same host asked GitHub for the same name, so a reinstall (or a second
    instance behind the same hostname) collided with the App the earlier install left on
    GitHub. Kept only so the preflight can look for such a leftover App by its slug."""
    host = urlsplit(instance_base).netloc or "hangar"
    return f"Hangar ({host})"


def default_app_name(instance_base: str, web_base: str, secret_key: str | None) -> str:
    """The App name the manifest proposes: ``Hangar (<host>) <suffix>``, at most 34 characters.

    The suffix is a short, stable fingerprint of *this* instance — an HMAC of the instance URL
    and GitHub host under ``HANGAR_SECRET_KEY`` — so the same instance always proposes the same
    name (the preflight shows the name the manifest will carry), while a reinstall with a fresh
    key, or another instance on the same hostname, proposes a different one instead of the
    GitHub-wide collision the old fixed name produced. The key itself is never revealed: six
    hex characters of an HMAC. The host is shortened to fit GitHub's limit. Operators can still
    edit the name on GitHub's creation page.
    """
    digest = hmac.new(
        (secret_key or "").encode(),
        f"hangar-github-app-name|{instance_base}|{web_base}".encode(),
        hashlib.sha256,
    ).hexdigest()[:_SUFFIX_LEN]
    host = urlsplit(instance_base).hostname or "hangar"
    room = APP_NAME_MAX - len("Hangar () ") - _SUFFIX_LEN
    if len(host) > room:
        host = host[:room].rstrip(".-")
    return f"Hangar ({host}) {digest}"


def app_slug_for(name: str) -> str:
    """The slug GitHub derives from an App name (lower-case, runs of anything that is not a
    letter or digit become one hyphen, trimmed). A prediction used only for the preflight
    probe; the slug GitHub actually assigns comes back from the manifest conversion."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _validated_name(name: str | None) -> str | None:
    if name is None:
        return None
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > APP_NAME_MAX or not app_slug_for(cleaned):
        raise HTTPException(
            status_code=400,
            detail=f"An App name needs 1–{APP_NAME_MAX} characters, including a letter or digit.",
        )
    return cleaned


def _build_manifest(
    instance_base: str, writable: bool, public: bool = False, *, name: str | None = None
) -> dict:
    """The GitHub App manifest. Webhooks are off for the MVP (no inbound dependency).

    ``public`` (HANGAR_GITHUB_APP_PUBLIC) controls installability: a private App can be
    installed only on the owner's account, so leaving it false confines Hangar to the
    operator's personal repos; true lets the operator install it on their orgs too.
    ``name`` is the App name proposed to GitHub (see :func:`default_app_name`).
    """
    return {
        "name": name or legacy_app_name(instance_base),
        "url": instance_base,
        "redirect_url": f"{instance_base}/api/v1/providers/github/app/created",
        "setup_url": f"{instance_base}/api/v1/providers/github/app/installed",
        "setup_on_update": True,
        "public": public,
        "default_permissions": _manifest_permissions(writable),
        "default_events": [],
        "hook_attributes": {
            # Required field even when inactive; webhooks are deferred (#25 non-goal).
            "url": f"{instance_base}/api/v1/webhooks/github-app",
            "active": False,
        },
    }


def _autosubmit_form(action: str, manifest: dict) -> str:
    """A tiny auto-submitting form that POSTs the manifest to GitHub (browser-driven)."""
    payload = html_escape(json.dumps(manifest), quote=True)
    return (
        "<!doctype html><html><head><title>Connecting to GitHub…</title></head>"
        '<body onload="document.forms[0].submit()">'
        f'<form method="post" action="{html_escape(action, quote=True)}">'
        f'<input type="hidden" name="manifest" value="{payload}">'
        '<noscript><button type="submit">Continue to GitHub</button></noscript>'
        "</form></body></html>"
    )


def _install_url(web_base: str, slug: str, state: str) -> str:
    return f"{web_base}{github_install_prefix(web_base)}/{slug}/installations/new?state={state}"


def _reject(reason: str, status: int = 400) -> JSONResponse:
    """A flow rejection the SPA never reaches via redirect (e.g. CSRF) — fail closed."""
    return JSONResponse({"detail": reason}, status_code=status)


def _spa_error(reason: str) -> RedirectResponse:
    """Send the browser back to the SPA with an error flag for a user-facing toast."""
    return RedirectResponse(f"/providers?connect_error={reason}", status_code=303)


@router.get("/new", include_in_schema=False)
async def app_new(
    request: Request,
    base_url: str = Query("https://github.com"),
    # Least privilege (spec 013 FR-004): read-only unless the operator opts into writes.
    writable: bool = Query(False),
    # The App name to propose (the preflight's suggestion, or the operator's own); defaults to
    # this instance's stable default name. GitHub still lets the operator edit it.
    name: str | None = Query(None),
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> Response:
    """Start the flow: provision (or reuse) the App for ``base_url`` and head to GitHub."""
    web = github_web_base(base_url)
    state = secrets.token_urlsafe(32)

    # Reuse an App already provisioned for this host — skip creation, go straight to install.
    existing = await get_app_registration(session, web)
    if existing is not None:
        request.session[_SESSION_KEY] = {"state": state, "base_url": web, "writable": writable}
        return RedirectResponse(_install_url(web, existing.slug, state), status_code=303)

    # Fail closed BEFORE GitHub creates anything: without a usable key Hangar could not store
    # the App's credentials on the way back, and the new App would be left orphaned on GitHub.
    if not can_store():
        return _spa_error("cannot_store")

    request.session[_SESSION_KEY] = {"state": state, "base_url": web, "writable": writable}
    instance = _instance_base_url(request, settings)
    manifest = _build_manifest(
        instance,
        writable,
        public=settings.github_app_public,
        name=_validated_name(name) or default_app_name(instance, web, settings.secret_key),
    )
    action = f"{web}/settings/apps/new?state={state}"
    return HTMLResponse(_autosubmit_form(action, manifest))


@router.get("/created", include_in_schema=False)
async def app_created(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> Response:
    """Manifest ``redirect_url``: exchange the code for App credentials; persist; go install."""
    saved = request.session.get(_SESSION_KEY) or {}
    if not saved.get("state") or not secrets.compare_digest(str(saved["state"]), state):
        return _reject("state mismatch")
    web = str(saved["base_url"])
    api = github_api_base(web)

    try:
        async with httpx.AsyncClient(timeout=30) as http:
            resp = await http.post(
                f"{api}/app-manifests/{code}/conversions",
                headers={"Accept": "application/vnd.github+json"},
            )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 — surface to the operator, log cause server-side
        log.warning("github_app.conversion_failed", base_url=web, error=str(exc))
        return _spa_error("conversion_failed")

    app_id = str(data["id"])
    slug = str(data["slug"])
    await upsert_app_registration(
        session,
        base_url=web,
        app_id=app_id,
        slug=slug,
        client_id=data.get("client_id"),
        private_key_ciphertext=encrypt(data["pem"]),
        webhook_secret_ciphertext=(
            encrypt(data["webhook_secret"]) if data.get("webhook_secret") else None
        ),
        client_secret_ciphertext=(
            encrypt(data["client_secret"]) if data.get("client_secret") else None
        ),
    )

    # Rotate the state across the second leg (single-use per hop).
    new_state = secrets.token_urlsafe(32)
    request.session[_SESSION_KEY] = {
        "state": new_state,
        "base_url": web,
        "writable": bool(saved.get("writable", False)),
    }
    return RedirectResponse(_install_url(web, slug, new_state), status_code=303)


async def _resolve_installation(
    app_id: str, pem: str, installation_id: int, api_base: str
) -> tuple[str, dict[str, str]]:
    """Resolve the installation's owner and its actual permissions (honest-state).

    The owner comes from the installation's account. The repository selection made on GitHub
    is NOT copied into Hangar's allowlist (spec 013 FR-014): discovery lists the
    installation's own grant, so a repo granted later appears on the next sync. The
    permissions decide which write tiers the connection may claim.
    """
    from githubkit import AppAuthStrategy, GitHub

    app_gh = GitHub(AppAuthStrategy(app_id, pem), base_url=api_base)
    inst = (await app_gh.arequest("GET", f"/app/installations/{installation_id}")).json()
    owner = (inst.get("account") or {}).get("login")
    if not owner:
        raise RuntimeError(f"installation {installation_id} has no resolvable account owner")
    perms = inst.get("permissions")
    return owner, perms if isinstance(perms, dict) else {}


async def find_app_connection(
    session: AsyncSession,
    *,
    base_url: str | None,
    owner: str | None = None,
    installation_id: int | None = None,
) -> ConnectionRow | None:
    """The live GitHub-App connection on ``base_url`` for ``owner`` or ``installation_id``.

    Used by the App flow to reconnect in place instead of creating a duplicate (spec 013
    FR-008) and to resolve GitHub's selection-change return (FR-009). Owner matching is
    case-insensitive, as GitHub logins are."""
    if base_url is None:  # any host (an installation id is unique per host's App)
        rows = list((await session.execute(select(ConnectionRow))).scalars().all())
    else:
        rows = await repo_store.list_connection_rows_for_base_url(session, base_url)
    # Prefer an installation-id match over an owner match.
    if installation_id is not None:
        for row in rows:
            if (
                not row.is_demo
                and row.app_id is not None
                and row.installation_id == installation_id
            ):
                return row
    # An owner match reconnects only a one-click ("GitHub App") connection: a bring-your-own
    # App connection for the same owner is the operator's own App and is left alone.
    for row in rows:
        if row.is_demo or row.app_id is None or row.auth_mode != _AUTH_MODE:
            continue
        if owner is not None and (row.owner or "").lower() == owner.lower():
            return row
    return None


def _spa_status(status: str, connection_id: str | None = None) -> RedirectResponse:
    """Send the browser back to the SPA with a structured, non-error status (spec 013)."""
    suffix = f"&connection={connection_id}" if connection_id else ""
    return RedirectResponse(f"/providers?connect_status={status}{suffix}", status_code=303)


@router.get("/installed", include_in_schema=False)
async def app_installed(
    request: Request,
    background: BackgroundTasks,
    installation_id: int | None = Query(None),
    setup_action: str | None = Query(None),
    state: str | None = Query(None),
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> Response:
    """App ``setup_url``: create (or reconnect) the connection from the real installation.

    Every return ends in a defined state (spec 013 FR-007–FR-009):

    - ``setup_action=request`` — an org member asked an owner to approve the install; nothing
      exists yet, so nothing is created (``connect_status=approval_pending``).
    - no ``installation_id`` — the install did not complete (``installation_incomplete``).
    - the same host + owner is already connected — updated in place (``reconnected``).
    - a selection change made on GitHub returns WITHOUT our state: only a read-only re-sync of
      the connection already holding that installation is scheduled (``selection_updated``);
      nothing is created or changed on an unauthenticated redirect.
    - otherwise a CSRF state mismatch is refused (400), as before.
    """
    saved = request.session.get(_SESSION_KEY) or {}
    state_ok = bool(
        saved.get("state") and state and secrets.compare_digest(str(saved["state"]), state)
    )

    if setup_action == "request":
        # Approval pending: GitHub has no installation for us to read yet. Safe to answer
        # with or without our state — it creates nothing.
        if state_ok:
            request.session.pop(_SESSION_KEY, None)
        log.info("github_app.install_requested", note="awaiting an org owner's approval")
        return _spa_status("approval_pending")

    if not state_ok:
        if setup_action == "update" and installation_id is not None:
            row = await find_app_connection(
                session, base_url=None, installation_id=int(installation_id)
            )
            if row is not None:
                sync = getattr(request.app.state, "sync", None)
                if sync is not None:
                    background.add_task(sync.sync_connection, row.id, trigger="manual")
                log.info("github_app.selection_updated", connection=row.id)
                return _spa_status("selection_updated", row.id)
        return _reject("state mismatch")

    web = str(saved["base_url"])
    if installation_id is None:
        request.session.pop(_SESSION_KEY, None)
        log.warning("github_app.install_incomplete", base_url=web)
        return _spa_error("installation_incomplete")

    reg = await get_app_registration(session, web)
    if reg is None:
        log.warning("github_app.no_registration", base_url=web)
        return _spa_error("no_registration")

    pem = decrypt(reg.private_key_ciphertext)
    try:
        owner, perms = await _resolve_installation(
            reg.app_id, pem, int(installation_id), github_api_base(web)
        )
    except Exception as exc:  # noqa: BLE001 — log cause server-side, generic message to UI
        log.warning("github_app.install_lookup_failed", base_url=web, error=str(exc))
        return _spa_error("installation_lookup_failed")
    write_caps = write_capabilities_granted(perms)

    existing = await find_app_connection(
        session, base_url=web, owner=owner, installation_id=int(installation_id)
    )
    request.session.pop(_SESSION_KEY, None)
    if existing is not None:
        conn = await reconnect_connection(
            session,
            existing,
            credential=pem,
            app_id=reg.app_id,
            installation_id=int(installation_id),
            write_capabilities=write_caps,
            actor=current_actor(request),
        )
        log.info("github_app.reconnected", connection=conn.id, base_url=web, owner=owner)
        return RedirectResponse(
            f"/providers?connected={conn.id}&connect_status=reconnected", status_code=303
        )

    conn = await add_connection(
        session,
        provider_type="github",
        label=f"gh:{owner}",
        scope=f"org · {owner}",
        auth_mode=_AUTH_MODE,
        credential=pem,
        writable=bool(saved.get("writable", False)),
        write_capabilities=write_caps,
        app_id=reg.app_id,
        installation_id=int(installation_id),
        owner=owner,
        # Watch everything the installation grants; Hangar-side narrowing stays optional.
        repo_allowlist=None,
        base_url=web,
    )

    # The SPA triggers the first refresh on return (?connected=); the scheduled poller would
    # pick it up on its next cycle regardless. No synchronous provider call on this redirect.
    log.info("github_app.connected", connection=conn.id, base_url=web, owner=owner)
    return RedirectResponse(f"/providers?connected={conn.id}", status_code=303)


async def _uninstall_one_installation(
    app_id: str, pem: str, installation_id: int, api_base: str
) -> tuple[bool, str | None]:
    """Uninstall one org's installation via the App JWT. Best-effort and idempotent.

    Returns ``(uninstalled, deep_link)``: ``(True, None)`` when the installation is gone (a
    404 counts — already uninstalled); ``(False, <installation settings URL>)`` when it could
    not be removed, so the operator can finish it by hand.
    """
    from githubkit import AppAuthStrategy, GitHub

    app_gh = GitHub(AppAuthStrategy(app_id, pem), base_url=api_base)
    html_url: str | None = None
    try:  # the lookup only feeds the fallback deep link — never fatal
        inst = (await app_gh.arequest("GET", f"/app/installations/{installation_id}")).json()
        html_url = inst.get("html_url") or None
    except Exception:  # noqa: BLE001
        pass
    try:
        await app_gh.arequest("DELETE", f"/app/installations/{installation_id}")
        return True, None
    except Exception as exc:  # noqa: BLE001 — a failure yields a manual-uninstall link, not an abort
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status == 404:  # already uninstalled — idempotent success
            return True, None
        log.warning("github_app.uninstall_one_failed", installation=installation_id, error=str(exc))
        return False, html_url


class RemoveConnectionResult(BaseModel):
    """Outcome of removing one connection (= one org). For a GitHub-App connection this also
    reflects the GitHub-side cleanup; for other providers only ``org``/``removed`` are set."""

    org: str | None = None  # the org/owner login, when known
    removed: bool = True  # the Hangar connection was dropped
    uninstalled: bool = False  # the org's App installation was removed on GitHub
    uninstall_url: str | None = None  # per-org deep link to finish uninstalling (auto failed)
    app_forgotten: bool = False  # this was the App's last connection → registration discarded
    delete_app_url: str | None = None  # deep link to finish deleting the App itself on GitHub


async def remove_github_app_connection(
    session: AsyncSession, row: ConnectionRow, actor: str
) -> RemoveConnectionResult:
    """Remove one GitHub-App-backed connection — i.e. drop one org from the App.

    Uninstalls that org's installation on GitHub (best-effort, using the App key while it is
    still held), drops the Hangar connection, and — when this was the App's **last** remaining
    connection — forgets the stored App registration and returns the deep link to finish
    deleting the App itself (GitHub has no delete-App API). Ordering follows Constitution III:
    act on GitHub while the credential exists, *then* discard it. Audited as one entry.
    """
    web = github_web_base(row.base_url or "https://github.com")
    reg = await get_app_registration(session, web)

    uninstalled, uninstall_url = False, None
    if reg is not None and row.installation_id is not None:
        pem = decrypt(reg.private_key_ciphertext)
        uninstalled, uninstall_url = await _uninstall_one_installation(
            reg.app_id, pem, int(row.installation_id), github_api_base(web)
        )

    # Other connections still backed by this App (same host + app_id) — the ones keeping it alive.
    siblings = [
        r
        for r in await repo_store.list_connection_rows_for_base_url(session, web)
        if r.app_id == row.app_id and r.id != row.id
    ]
    await remove_connection(session, row.id)

    delete_app_url: str | None = None
    app_forgotten = False
    if reg is not None and not siblings:  # last one out → retire the App
        await repo_store.delete_app_registration(session, web)
        delete_app_url = github_app_delete_url(web, reg.slug)
        app_forgotten = True

    await record_correction(
        session,
        actor=actor,
        connection_label=row.label or f"gh:{row.owner}",
        repo_id="-",
        check_label="Connection removed",
        result=(
            f"removed {row.owner or row.id}"
            + (" · uninstalled on GitHub" if uninstalled else "")
            + (f" · forgot App {reg.slug}" if app_forgotten and reg else "")
        ),
        pr_url=delete_app_url or "",
    )
    log.info(
        "github_app.connection_removed",
        connection=row.id,
        owner=row.owner,
        uninstalled=uninstalled,
        app_forgotten=app_forgotten,
    )
    return RemoveConnectionResult(
        org=row.owner,
        removed=True,
        uninstalled=uninstalled,
        uninstall_url=uninstall_url,
        app_forgotten=app_forgotten,
        delete_app_url=delete_app_url,
    )


# ------------------------------------------------------------------------------------------
# Preflight + "Use an existing Hangar App" (the reinstall / orphaned-App recovery path).
#
# GitHub App names are unique across the whole GitHub host. An App created by an earlier
# Hangar install — one whose database was wiped, or that forgot the App when its last
# connection was removed — still exists on GitHub, and GitHub refuses a second App with the
# same name. These endpoints make that visible before the operator is sent to GitHub, and let
# Hangar adopt the existing App from a freshly generated private key.

NameStatus = Literal["public_app_exists", "no_public_app", "unchecked"]


class AppNameCheck(BaseModel):
    """What an anonymous ``GET /apps/{slug}`` said about one App name.

    ``public_app_exists`` — a *public* App with that slug exists, so GitHub will refuse the name;
    ``no_public_app`` — GitHub returned 404, which is inconclusive: private Apps are hidden from
    anonymous reads, so one may still exist; ``unchecked`` — GitHub could not be asked (network
    error, rate limit, unexpected status). Never a guessed "available"."""

    name: str
    slug: str
    status: NameStatus
    app_url: str | None = None  # the existing App's public page, when one was found


class RegisteredApp(BaseModel):
    slug: str
    app_id: str


class AppPreflight(BaseModel):
    base_url: str  # the GitHub browser host this preflight is for
    app_name: str  # the name the manifest will propose (editable on GitHub's page)
    name_check: AppNameCheck
    # The pre-0.5.2 default name, checked too: an App an earlier install left behind.
    legacy_name_check: AppNameCheck | None = None
    registration: RegisteredApp | None = None  # Hangar already holds an App for this host
    can_store: bool  # a usable HANGAR_SECRET_KEY is set (the flow refuses otherwise)
    apps_settings_url: str  # where the operator's own Apps are listed on GitHub


async def _check_name(http: httpx.AsyncClient, api: str, name: str) -> AppNameCheck:
    slug = app_slug_for(name)
    try:
        resp = await http.get(
            f"{api}/apps/{quote(slug, safe='')}",
            headers={"Accept": "application/vnd.github+json"},
        )
    except httpx.HTTPError as exc:
        log.info("github_app.name_check_unreachable", slug=slug, error=str(exc))
        return AppNameCheck(name=name, slug=slug, status="unchecked")
    if resp.status_code == 200:
        body = resp.json() if resp.content else {}
        url = body.get("html_url") if isinstance(body, dict) else None
        return AppNameCheck(name=name, slug=slug, status="public_app_exists", app_url=url)
    if resp.status_code == 404:
        return AppNameCheck(name=name, slug=slug, status="no_public_app")
    log.info("github_app.name_check_inconclusive", slug=slug, status=resp.status_code)
    return AppNameCheck(name=name, slug=slug, status="unchecked")


@router.get("/preflight", response_model=AppPreflight)
async def app_preflight(
    request: Request,
    base_url: str = Query("https://github.com"),
    name: str | None = Query(None),
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> AppPreflight:
    """What one-click connect is about to do on ``base_url``, checked before leaving Hangar.

    An explicit operator action (the Add-connection dialog asks when the operator chooses
    *Connect with GitHub*), never a dashboard read. Makes at most two anonymous GitHub reads.
    """
    web = github_web_base(base_url)
    instance = _instance_base_url(request, settings)
    app_name = _validated_name(name) or default_app_name(instance, web, settings.secret_key)
    reg = await get_app_registration(session, web)
    registration = RegisteredApp(slug=reg.slug, app_id=reg.app_id) if reg else None

    api = github_api_base(web)
    async with httpx.AsyncClient(timeout=10) as http:
        name_check = await _check_name(http, api, app_name)
        legacy = legacy_app_name(instance)
        legacy_check = (
            await _check_name(http, api, legacy)
            if app_slug_for(legacy) != name_check.slug
            else None
        )
    return AppPreflight(
        base_url=web,
        app_name=app_name,
        name_check=name_check,
        legacy_name_check=legacy_check,
        registration=registration,
        can_store=can_store(),
        apps_settings_url=f"{web}/settings/apps",
    )


class ExistingAppRequest(BaseModel):
    base_url: str = "https://github.com"
    # The App's numeric ID, its Client ID (Iv…), or its slug (public Apps only: a private
    # App's slug cannot be resolved without a key, so the settings page's App ID is asked for).
    app: str = Field(min_length=1, max_length=128)
    # A private key generated for that App on GitHub (PEM). Write-only; encrypted at rest.
    private_key: str = Field(min_length=1, max_length=16384)
    writable: bool = False


class MissingPermission(BaseModel):
    permission: str
    needed: str  # "read" | "write"
    granted: str | None  # what the App has now ("read", or None when not granted)
    for_writes: bool  # needed only for the writable tier (fix PRs / settings fixes)


class ExistingAppResult(BaseModel):
    app_id: str
    slug: str
    name: str
    owner: str | None
    install_url: str  # continue here: GitHub's install page, carrying this flow's state
    settings_url: str  # the App's settings page (permissions, Setup URL, private keys)
    expected_setup_url: str  # the Setup URL the App must carry to return to this Hangar
    missing_permissions: list[MissingPermission]
    replaced_key: bool  # Hangar already held this App; its stored key was replaced


_LEVEL = {"read": 1, "write": 2, "admin": 3}


def missing_permissions(granted: dict[str, str], writable: bool) -> list[MissingPermission]:
    """Compare an App's permissions with what Hangar's checks (and, if asked, writes) need."""
    read_set = manifest_permissions(False)
    out: list[MissingPermission] = []
    for perm, needed in manifest_permissions(writable).items():
        have = granted.get(perm)
        if _LEVEL.get(have or "", 0) >= _LEVEL[needed]:
            continue
        out.append(
            MissingPermission(
                permission=perm,
                needed=needed,
                granted=have,
                for_writes=_LEVEL[needed] > _LEVEL.get(read_set.get(perm, ""), 0),
            )
        )
    return out


def _load_private_key(pem: str) -> str:
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    text = pem.strip() + "\n"
    try:
        load_pem_private_key(text.encode(), password=None)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                "That is not an unencrypted PEM private key. Use the .pem file GitHub downloads "
                "when you choose 'Generate a private key' on the App's settings page."
            ),
        ) from exc
    return text


async def _resolve_app_identifier(api: str, ident: str) -> tuple[str, str | None]:
    """``(JWT issuer, slug the operator named)``: an App ID or Client ID is used as-is; a slug
    is resolved anonymously, which works only for a public App."""
    if ident.isdigit() or ident.startswith("Iv"):
        return ident, None
    slug = ident.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
        raise HTTPException(status_code=400, detail="Enter the App's ID, Client ID or slug.")
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            resp = await http.get(
                f"{api}/apps/{slug}", headers={"Accept": "application/vnd.github+json"}
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Could not reach GitHub.") from exc
    if resp.status_code == 404:
        raise HTTPException(
            status_code=404,
            detail=(
                f"GitHub shows no public App with the slug '{slug}'. A private App is hidden "
                "from Hangar until it has a key: enter the App ID shown on the App's settings "
                "page instead."
            ),
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"GitHub answered {resp.status_code}.")
    return str(resp.json()["id"]), slug


@router.post("/existing", response_model=ExistingAppResult)
async def app_use_existing(
    body: ExistingAppRequest,
    request: Request,
    session: AsyncSession = Depends(session_dep),
    settings: Settings = Depends(settings_dep),
) -> ExistingAppResult:
    """Adopt a GitHub App that already exists — typically one an earlier Hangar install left.

    The operator generates a new private key for the App on GitHub and hands it over. Hangar
    proves the key by minting an App JWT and reading ``GET /app`` (which must be the App the
    operator named), reports any permission the App lacks for the checks (and, when asked, the
    writes), stores the registration encrypted exactly as the manifest flow does, and returns
    the install URL — from there the flow is the same as reusing an already-registered App.
    Nothing is created on GitHub, and no connection exists until the install returns.
    """
    if not can_store():
        raise HTTPException(
            status_code=409,
            detail="No usable HANGAR_SECRET_KEY — Hangar cannot store the App's key.",
        )
    web = github_web_base(body.base_url)
    api = github_api_base(web)
    pem = _load_private_key(body.private_key)
    issuer, named_slug = await _resolve_app_identifier(api, body.app.strip())

    from githubkit import AppAuthStrategy, GitHub

    try:
        app_gh = GitHub(AppAuthStrategy(issuer, pem), base_url=api)
        app = (await app_gh.arequest("GET", "/app")).json()
    except Exception as exc:  # noqa: BLE001 — classify for the operator; cause logged
        status = getattr(getattr(exc, "response", None), "status_code", None)
        log.warning("github_app.existing_verify_failed", base_url=web, status=status)
        if status in (401, 403, 404):
            raise HTTPException(
                status_code=400,
                detail=(
                    "GitHub did not accept this key for that App. Check the App ID, and use a "
                    "private key generated for this same App."
                ),
            ) from exc
        raise HTTPException(
            status_code=502, detail="Could not verify the App with GitHub."
        ) from exc

    app_id, slug = str(app.get("id", "")), str(app.get("slug", ""))
    if not app_id or not slug:
        raise HTTPException(status_code=502, detail="GitHub returned an App without an id.")
    if (issuer.isdigit() and issuer != app_id) or (named_slug and named_slug != slug):
        raise HTTPException(
            status_code=400,
            detail=f"The key belongs to App '{slug}' (ID {app_id}), not the App you named.",
        )

    existing = await get_app_registration(session, web)
    if existing is not None and existing.app_id != app_id:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Hangar already uses App '{existing.slug}' for {web}. Remove the connections "
                "that use it first; Hangar keeps one App per GitHub host."
            ),
        )

    owner = app.get("owner") if isinstance(app.get("owner"), dict) else {}
    owner_login = (owner or {}).get("login")
    org = owner_login if (owner or {}).get("type") == "Organization" else None
    perms = app.get("permissions") if isinstance(app.get("permissions"), dict) else {}

    await upsert_app_registration(
        session,
        base_url=web,
        app_id=app_id,
        slug=slug,
        client_id=app.get("client_id"),
        private_key_ciphertext=encrypt(pem),
        # GitHub never hands these back after creation; webhooks are off on Hangar's Apps.
        webhook_secret_ciphertext=None,
        client_secret_ciphertext=None,
    )
    log.info("github_app.existing_adopted", base_url=web, slug=slug, replaced=existing is not None)

    state = secrets.token_urlsafe(32)
    request.session[_SESSION_KEY] = {"state": state, "base_url": web, "writable": body.writable}
    instance = _instance_base_url(request, settings)
    return ExistingAppResult(
        app_id=app_id,
        slug=slug,
        name=str(app.get("name") or slug),
        owner=owner_login,
        install_url=_install_url(web, slug, state),
        settings_url=github_app_settings_url(web, slug, org),
        expected_setup_url=f"{instance}/api/v1/providers/github/app/installed",
        missing_permissions=missing_permissions(perms or {}, body.writable),
        replaced_key=existing is not None,
    )
