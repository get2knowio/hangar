"""Restore-drill isolation: keep an instance from reaching any provider (spec 007).

``HANGAR_ISOLATE_PROVIDERS=true`` is for a drill instance started from a production backup:
it may hold real credentials and the real key, and must still never poll a provider, open a
pull request or uninstall anything. Three layers, all restrictions:

1. The provider seam (``providers.registry.provider_for``) refuses every **live** connection
   with :class:`ProviderIsolatedError`, so sync, remediation, merge confirmation, repo
   listing and bulk remediation never reach an adapter. Demo connections are unaffected.
2. :class:`ProviderIsolationMiddleware` refuses the routes that reach a provider *outside*
   that seam: the GitHub App manifest/installation flow, and connection removal (which
   uninstalls a GitHub App installation on the provider).
3. The lifespan does not start the background poller.

The primary control is still the network: run a drill without egress (see
``docs/operations/recovery-drill.md``). This switch is defence in depth and never relaxes the
access mode, bind, HMAC, key or credential checks.
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from hangar.persistence.crypto import CredentialMissingError

SETTING = "HANGAR_ISOLATE_PROVIDERS"

# Routes that reach a provider without going through ``provider_for``. Keep in step with the
# routers: the GitHub App flow router is mounted at /api/v1/providers/github/app.
_REFUSED_PREFIXES: tuple[str, ...] = ("/api/v1/providers/github/app",)
_REFUSED_DELETE_PREFIX = "/api/v1/providers/"


class ProviderIsolatedError(CredentialMissingError):
    """A live connection may not act because provider isolation is on.

    Subclasses :class:`CredentialMissingError` ("this connection cannot act") so every path
    that already fails closed on a missing credential — sync, bulk remediation, the 409
    mapping — fails closed on isolation too, with no change to those paths.
    """


def isolated_error(connection_id: str) -> ProviderIsolatedError:
    return ProviderIsolatedError(
        f"Provider isolation is on ({SETTING}=true): connection '{connection_id}' will not "
        "contact its provider from this instance. Unset it only on the instance that should "
        "act on the real fleet."
    )


def refuses(method: str, path: str) -> bool:
    """Whether isolation refuses this request outright (it would reach a provider)."""
    if any(path == p or path.startswith(p + "/") for p in _REFUSED_PREFIXES):
        return True
    return method.upper() == "DELETE" and path.startswith(_REFUSED_DELETE_PREFIX)


class ProviderIsolationMiddleware:
    """Answer 409 for the provider-reaching routes outside the seam (installed only when on)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and refuses(scope.get("method", ""), scope.get("path", "")):
            response = JSONResponse(
                {
                    "detail": (
                        f"Provider isolation is on ({SETTING}=true): this action would "
                        "contact a provider, so it is refused on this instance."
                    )
                },
                status_code=409,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
