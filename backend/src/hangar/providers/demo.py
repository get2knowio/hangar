"""Demo provider — simulates corrections for credential-less (seeded) connections.

The prototype fixtures have no real credentials, and Hangar must be demoable and its
tests deterministic without a live platform. For any connection without a stored
credential, corrections are *simulated* exactly as the prototype's ``fire``/``deep``
do — opening a (synthetic) PR or applying settings, with no network I/O — while a
connection with a real credential is served by the concrete adapter. The remediation
service owns idempotency/audit/state, so the simulation only needs to return the shape.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from hangar.domain.models import Capability, ProviderConnection, PrState, RemediationKind, Repo
from hangar.providers.base import (
    CorrectionPlan,
    CorrectionRequest,
    CorrectionResult,
    Discovery,
    PullRequestStatus,
    RepoListing,
    SettingChange,
    WebhookEvent,
    provider_name,
)

_PROVIDER_HOST = {"github": "github.com", "gitea": "gitea.local"}


class DemoProvider:
    # Demo connections are created by the seed path, not add_connection, so this default is
    # unused in practice; present for RepoProvider Protocol conformance.
    default_auth_mode = ""

    def __init__(self, provider_type: str) -> None:
        self.provider_type = provider_type

    def declared_capabilities(self) -> set[Capability]:
        return set()

    async def list_repos(self, connection: ProviderConnection) -> list[str]:
        # No discovery for demo connections — seeded snapshots stand as-is.
        return []

    async def discover_repos(self, connection: ProviderConnection) -> Discovery:
        # Demo connections have no discovery at all, so their (empty) listing is never
        # authoritative: nothing may be pruned on it (spec 006 FR-012).
        return Discovery([], complete=False)

    async def list_repo_listings(self, connection: ProviderConnection) -> list[RepoListing]:
        # Demo connections have no live discovery; the picker shows nothing to select.
        return []

    async def interrogate(
        self, connection: ProviderConnection, repo_ref: str, *, previous: Repo | None = None
    ) -> Repo | None:
        # Demo connections have no live data; the seeded snapshot stands as-is. Prefer the
        # cached snapshot so a refresh never clobbers rich fixtures with empty defaults.
        return previous if previous is not None else Repo(id=repo_ref, connection_id=connection.id)

    def deep_link(self, connection: ProviderConnection, repo: Repo, check_id: str) -> str:
        host = _PROVIDER_HOST.get(self.provider_type, "example.com")
        return f"https://{host}/{connection.owner}/{repo.id}"

    def pr_url(self, connection: ProviderConnection, repo: Repo, pr_number: int | None) -> str:
        host = _PROVIDER_HOST.get(self.provider_type, "example.com")
        return f"https://{host}/{connection.owner}/{repo.id}/pull/{pr_number}"

    def _pr_path(self, check_id: str) -> str:
        if self.provider_type == "gitea":
            from hangar.providers.gitea.adapter import _PR_FILES as files
        else:
            from hangar.providers.github.adapter import _PR_FILES as files
        if check_id not in files:
            raise ValueError(f"no content correction for check '{check_id}'")
        return files[check_id]

    async def plan_correction(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionPlan:
        """A SIMULATED plan (``simulated=True``): rendered with the same content templates as
        the live adapters, against no provider — the demo has no files or settings to read,
        so current values are unknown (None) and the file is treated as absent."""
        from hangar.providers import remediation_content as rc

        kind = request.kind
        if kind is RemediationKind.deep_link:
            return CorrectionPlan(
                check_id=request.check_id,
                kind=kind,
                simulated=True,
                deep_link_url=self.deep_link(connection, request.repo, request.check_id),
            )
        if kind is RemediationKind.report:
            return CorrectionPlan(check_id=request.check_id, kind=kind, simulated=True)
        if kind is RemediationKind.settings_patch:
            return CorrectionPlan(
                check_id=request.check_id,
                kind=kind,
                simulated=True,
                settings=[
                    SettingChange(name, label, None, True)
                    for name, label in rc.SETTINGS.get(request.check_id, [])
                ],
                side_effects=rc.settings_side_effects(request.check_id),
            )
        path = self._pr_path(request.check_id)
        content = rc.proposed_content(
            request.check_id,
            path,
            owner=connection.owner,
            repo=request.repo.id,
            year=datetime.now(UTC).year,
            target=request.target,
        )
        effects = rc.side_effects(request.check_id, path, existing=False)
        return CorrectionPlan(
            check_id=request.check_id,
            kind=kind,
            simulated=True,
            path=path,
            base_branch=request.repo.default_branch,
            branch=f"hangar/{request.check_id}",
            title=rc.pr_title(request.check_label),
            body=rc.pr_body(request.check_label, path, effects),
            content=content,
            diff=rc.unified_diff(path, None, content),
            side_effects=effects,
        )

    async def pull_request_status(
        self, connection: ProviderConnection, repo: Repo, pr_number: int
    ) -> PullRequestStatus:
        """Simulated: a demo PR is reported merged when asked (the prototype's Mark merged).
        The remediation service labels everything that follows as simulated."""
        return PullRequestStatus(number=pr_number, state=PrState.merged)

    async def correct(
        self, connection: ProviderConnection, request: CorrectionRequest
    ) -> CorrectionResult:
        name = provider_name(self.provider_type)
        if request.kind is RemediationKind.deep_link:
            return CorrectionResult(
                applied=True,
                deep_link_url=self.deep_link(connection, request.repo, request.check_id),
                summary=f"Opened in {name}",
            )
        if request.kind is RemediationKind.report:
            return CorrectionResult(applied=True, summary="Reported")
        if request.kind is RemediationKind.settings_patch:
            return CorrectionResult(applied=True, summary="Settings applied")
        # config_pr — the service assigns the PR number and builds the URL.
        return CorrectionResult(applied=True, summary="PR opened")

    async def subscribe(self, connection: ProviderConnection) -> None:
        return None

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, secret: str) -> bool:
        # Demo connections have no real provider, so no inbound webhooks to verify.
        return False

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent | None:
        return None
