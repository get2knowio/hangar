"""Provider adapter registry — maps a ``provider_type`` to its adapter (Constitution I).

Adding a provider is a registration here plus an adapter module; the core never learns
a new branch.
"""

from __future__ import annotations

from hangar.config import get_settings
from hangar.domain.models import ProviderConnection
from hangar.isolation import isolated_error
from hangar.persistence.crypto import CredentialMissingError
from hangar.providers.base import RepoProvider
from hangar.providers.demo import DemoProvider
from hangar.providers.gitea.adapter import GiteaAdapter
from hangar.providers.github.adapter import GitHubAdapter

_ADAPTERS: dict[str, RepoProvider] = {
    "github": GitHubAdapter(),
    "gitea": GiteaAdapter(),
}


def get_provider(provider_type: str) -> RepoProvider:
    try:
        return _ADAPTERS[provider_type]
    except KeyError as exc:
        raise ValueError(f"no adapter registered for provider type '{provider_type}'") from exc


def provider_for(connection: ProviderConnection) -> RepoProvider:
    """Pick the adapter for a connection (spec 003: demo and live are separate).

    Only a seeded **demo fixture** (``is_demo``) is served by the :class:`DemoProvider`,
    which simulates corrections with no network I/O. A **live** connection uses the concrete
    adapter and must carry a credential: without one it fails closed with
    :class:`CredentialMissingError` — never a silent fall back to the simulator, which would
    present a credential-less connection as a healthy, empty one (#205). With provider
    isolation on (``HANGAR_ISOLATE_PROVIDERS``, spec 007) every live connection refuses.
    """
    if connection.is_demo:
        return DemoProvider(connection.provider_type)
    if get_settings().isolate_providers:
        # Restore drill (spec 007): a live connection never reaches its provider here.
        raise isolated_error(connection.id)
    if not connection.has_credential:
        raise CredentialMissingError(
            f"Connection '{connection.id}' has no stored credential, so Hangar cannot read or "
            "change it. Replace its credential or remove and re-add the connection."
        )
    return get_provider(connection.provider_type)


def supported_types() -> list[str]:
    return list(_ADAPTERS)
