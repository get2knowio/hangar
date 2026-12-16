"""Advertised connection paths and how far each is qualified (spec 013 FR-019–FR-021).

Each way of connecting Hangar to a provider is qualified **independently**: hermetic tests
prove the code path, and only a recorded real read-only run on an authorized account makes a
path ``live_verified``. Nothing here is set to ``True`` without such a run being recorded in
the release ledger (Constitution VIII) — the UI and ``docs/connecting.md`` label every other
path "not verified against a live account".

This is provider data (path ids name platforms), so it lives in the provider seam; services
and the API only pass the structured result through.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from hangar.domain.models import Capability, ProviderConnection
from hangar.providers.github.adapter import _DOTCOM_HOSTS, github_web_base
from hangar.providers.github.permissions import write_grant_for


@dataclass(frozen=True, slots=True)
class ConnectionPath:
    id: str
    label: str
    provider_type: str
    hermetic_tests: tuple[str, ...]
    live_verified: bool
    note: str


_GH_FLOW = "backend/tests/integration/test_github_app_flow.py"
_FIRST = "backend/tests/integration/test_first_connection.py"

PATHS: tuple[ConnectionPath, ...] = (
    ConnectionPath(
        id="github-app",
        label="GitHub.com — one-click GitHub App",
        provider_type="github",
        hermetic_tests=(_GH_FLOW, _FIRST),
        live_verified=False,
        note="Manifest, install return and discovery are proven against a stubbed GitHub; "
        "no real read-only run is recorded yet.",
    ),
    ConnectionPath(
        id="github-byo-app",
        label="GitHub — bring your own App (App ID + installation ID + key)",
        provider_type="github",
        hermetic_tests=(_FIRST, "backend/tests/integration/test_github_live.py"),
        live_verified=False,
        note="You create and permission the App yourself; use the table in the guide.",
    ),
    ConnectionPath(
        id="github-pat",
        label="GitHub — personal access token",
        provider_type="github",
        hermetic_tests=(_FIRST, "backend/tests/integration/test_credential_reuse.py"),
        live_verified=False,
        note="Fine-grained or classic; Hangar cannot read a token's scopes, so checks it "
        "cannot read stay unknown.",
    ),
    ConnectionPath(
        id="github-ghes",
        label="GitHub Enterprise Server (your host)",
        provider_type="github",
        hermetic_tests=(_GH_FLOW, "backend/tests/unit/test_github_host_derivation.py"),
        live_verified=False,
        note="API at <host>/api/v3; no GHES version has been run.",
    ),
    ConnectionPath(
        id="github-ghec-dr",
        label="GitHub Enterprise Cloud with data residency (*.ghe.com)",
        provider_type="github",
        hermetic_tests=(_FIRST, "backend/tests/unit/test_github_host_derivation.py"),
        live_verified=False,
        note="API at api.<tenant>.ghe.com; no tenant has been run.",
    ),
    ConnectionPath(
        id="gitea-1.24",
        label="Gitea 1.24 (self-hosted)",
        provider_type="gitea",
        hermetic_tests=(
            "backend/tests/integration/test_gitea_interrogate.py",
            "backend/tests/contract/test_gitea_contract.py",
        ),
        live_verified=False,
        note="A CI job reads a real Gitea 1.24 container (.github/workflows/gitea-live.yml); "
        "your own instance is not yet recorded. Other Gitea versions are untested.",
    ),
)

_BY_ID = {p.id: p for p in PATHS}


def path_for(connection: ProviderConnection) -> ConnectionPath | None:
    """The advertised path a connection was made through (None for a demo fixture)."""
    if connection.is_demo:
        return None
    if connection.provider_type == "gitea":
        return _BY_ID["gitea-1.24"]
    if connection.provider_type != "github":
        return None
    web = github_web_base(connection.base_url or "https://github.com")
    host = urlsplit(web).netloc
    if host not in _DOTCOM_HOSTS:
        return _BY_ID["github-ghec-dr" if host.endswith(".ghe.com") else "github-ghes"]
    if connection.app_id is not None:
        # The one-click flow labels its connections "GitHub App"; a manually entered App is
        # the bring-your-own path.
        return _BY_ID["github-app" if connection.auth_mode == "GitHub App" else "github-byo-app"]
    return _BY_ID["github-pat"]


_WRITE_CAPS = (Capability.open_pull_request, Capability.write_settings)


def unavailable_capabilities(connection: ProviderConnection) -> list[dict[str, str]]:
    """Write capabilities this connection does not hold, each with the grant it would need.

    Shown on the card so an operator sees what a read-only connection cannot do, without
    Hangar asking for wider access (spec 013 FR-006).
    """
    granted = set(connection.granted_capabilities)
    out: list[dict[str, str]] = []
    for cap in _WRITE_CAPS:
        if cap in granted:
            continue
        grant = write_grant_for(cap)
        if grant is None:  # pragma: no cover - every write capability has a grant row
            continue
        if connection.provider_type == "gitea":
            needs = grant.gitea
        elif connection.app_id is not None:
            needs = "GitHub App permission " + ", ".join(grant.app)
        else:
            needs = f"fine-grained token: {grant.fine_grained}; classic token: {grant.classic}"
        out.append({"capability": cap.value, "needs": needs})
    return out
