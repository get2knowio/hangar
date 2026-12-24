"""Prototype fixture data — the exact CONNECTIONS / REPOS / audit seed from
``docs/prototype/Hangar.dc.html``.

Seeding on first boot lets Hangar render identically to the normative prototype and
gives the test suites deterministic data without a live GitHub. Real connections added
via the Providers screen are interrogated by the adapters and overwrite/augment this.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TypedDict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from hangar.domain.checks import all_checks
from hangar.domain.models import Capability, RepoTrait, UnknownReason
from hangar.domain.policy import default_policy
from hangar.persistence.models import AuditRow, ConnectionRow, PolicyRow, RepoRow

_WRITE_CAPS = [
    Capability.read_settings,
    Capability.read_files,
    Capability.read_alerts,
    Capability.read_org_policy,
    Capability.write_settings,
    Capability.open_pull_request,
    Capability.deep_link,
    Capability.subscribe_webhooks,
]
_READ_CAPS = [
    Capability.read_settings,
    Capability.read_files,
    Capability.read_alerts,
    Capability.deep_link,
]


class _Conn(TypedDict):
    id: str
    label: str
    provider_type: str
    scope: str
    auth_mode: str
    caps: list[Capability]
    sync: str


class _Alerts(TypedDict):
    c: int
    h: int
    m: int
    l: int  # noqa: E741 - mirrors the prototype fixture key (severity "low")


class _Repo(TypedDict):
    id: str
    conn: str
    desc: str
    openPRs: int
    depPRs: int
    ci: str
    alerts: _Alerts
    rel: int | None
    fails: list[str]
    unknowns: list[str]


class _Audit(TypedDict):
    t: str
    repo: str
    check: str
    conn: str
    result: str


# The demo's simulated detectors declare what they evaluated, exactly as the live adapters
# do (#204): a Gitea fixture repo reports the GitHub-only signals as `unavailable` and the
# reads the Gitea adapter has not wired as `not_evaluated`, never a pass by omission. Every
# other fixture unknown stands for a scope the demo connection lacks.
_GITEA_UNAVAILABLE = frozenset(
    {
        "dependabot_alerts",
        "dependabot_security_updates",
        "dependency_graph",
        "secret_scanning",
        "private_vulnerability_reporting",
        "code_scanning",
        "workflow_permissions",
        "two_fa",
    }
)
_GITEA_NOT_WIRED = frozenset({"binary_artifacts", "signed_commits"})


def _seed_determinations(
    r: _Repo, provider_type: str
) -> tuple[list[str], list[str], dict[str, str]]:
    """(evaluated, unknowns, unknown_reasons) for one fixture repo."""
    not_evaluated: frozenset[str] = frozenset()
    unavailable: frozenset[str] = frozenset()
    if provider_type == "gitea":
        not_evaluated, unavailable = _GITEA_NOT_WIRED, _GITEA_UNAVAILABLE
    fails = set(r["fails"])
    unknowns = (set(r["unknowns"]) | not_evaluated | unavailable) - fails
    reasons: dict[str, str] = {}
    for cid in unknowns:
        if cid in not_evaluated:
            reasons[cid] = UnknownReason.not_evaluated.value
        elif cid in unavailable:
            reasons[cid] = UnknownReason.unavailable.value
        else:
            reasons[cid] = UnknownReason.missing_permission.value
    evaluated = [c.id for c in all_checks() if c.id not in not_evaluated | unavailable]
    return evaluated, sorted(unknowns), dict(sorted(reasons.items()))


# Demo repository facts (spec 018). The simulator observes nothing, so every fact says so in
# its evidence. Fixture repos have every fact unless listed here, so the demo exercises check
# applicability: a repo without a Dockerfile, workflows, manifest or release reads those
# rule-bearing checks as not applicable. A Gitea repo's owner kind is undetermined
# (``unavailable``), as the live Gitea adapter reports it.
_DEMO_EVIDENCE = "Demo fixture (simulated; no provider was read)"
_DEMO_ABSENT_TRAITS: dict[str, frozenset[RepoTrait]] = {
    "lan-dns": frozenset(
        {
            RepoTrait.has_dockerfile,
            RepoTrait.has_workflows,
            RepoTrait.publishes_releases,
            RepoTrait.package_manifest,
        }
    ),
}


def _seed_traits(r: _Repo, provider_type: str) -> dict:
    """Stored repository facts for one fixture repo (``RepoRow.traits`` shape)."""
    absent = _DEMO_ABSENT_TRAITS.get(r["id"], frozenset())
    out: dict[str, dict] = {}
    for trait in RepoTrait:
        if trait is RepoTrait.org_owned and provider_type == "gitea":
            out[trait.value] = {
                "value": None,
                "evidence": "Gitea's repository read does not say whether the owner is an organization",
                "reason": UnknownReason.unavailable.value,
            }
            continue
        out[trait.value] = {
            "value": trait not in absent,
            "evidence": _DEMO_EVIDENCE,
            "reason": None,
        }
    return out


CONNECTIONS: list[_Conn] = [
    dict(
        id="gh-main",
        label="gh:get2knowio",
        provider_type="github",
        scope="org · 9 repos",
        auth_mode="GitHub App #4471",
        caps=_WRITE_CAPS,
        sync="2m ago",
    ),
    dict(
        id="gh-labs",
        label="gh:get2know-labs",
        provider_type="github",
        scope="org · 3 repos",
        auth_mode="GitHub App #4471",
        caps=_WRITE_CAPS,
        sync="6m ago",
    ),
    dict(
        id="gitea",
        label="gitea:homelab",
        provider_type="gitea",
        scope="user · 2 repos",
        auth_mode="Scoped token",
        caps=_READ_CAPS,
        sync="12m ago",
    ),
]

REPOS: list[_Repo] = [
    dict(
        id="hola",
        conn="gh-main",
        desc="Homelab Compose deployer CLI",
        openPRs=4,
        depPRs=2,
        ci="pass",
        alerts=dict(c=0, h=0, m=1, l=2),
        rel=None,
        fails=["two_fa"],
        unknowns=[],
    ),
    dict(
        id="hangar",
        conn="gh-main",
        desc="Fleet control plane (this app)",
        openPRs=6,
        depPRs=3,
        ci="fail",
        alerts=dict(c=1, h=1, m=0, l=0),
        rel=9,
        fails=[
            "cooldown",
            "license",
            "branch_protection",
            "code_scanning",
            "conventional",
            "sbom",
            "signed_releases",
        ],
        unknowns=["two_fa"],
    ),
    dict(
        id="get2know-web",
        conn="gh-main",
        desc="Marketing & docs site",
        openPRs=2,
        depPRs=1,
        ci="pass",
        alerts=dict(c=0, h=0, m=0, l=1),
        rel=3,
        fails=["security_md", "templates"],
        unknowns=["two_fa"],
    ),
    dict(
        id="conventional-bot",
        conn="gh-main",
        desc="Commit-lint GitHub App",
        openPRs=1,
        depPRs=0,
        ci="pass",
        alerts=dict(c=0, h=1, m=0, l=0),
        rel=None,
        fails=["license", "changelog"],
        unknowns=["dep_review"],
    ),
    dict(
        id="homelab-compose",
        conn="gh-main",
        desc="Traefik + services stack",
        openPRs=3,
        depPRs=2,
        ci="fail",
        alerts=dict(c=0, h=0, m=2, l=1),
        rel=21,
        fails=[
            "cooldown",
            "dependabot_updates",
            "branch_protection",
            "pinned_deps",
            "signed_releases",
        ],
        unknowns=[],
    ),
    dict(
        id="release-please-config",
        conn="gh-main",
        desc="Shared release config",
        openPRs=0,
        depPRs=0,
        ci="pass",
        alerts=dict(c=0, h=0, m=0, l=0),
        rel=None,
        fails=["two_fa"],
        unknowns=[],
    ),
    dict(
        id="dotfiles",
        conn="gh-main",
        desc="Personal shell + editor config",
        openPRs=0,
        depPRs=0,
        ci="none",
        alerts=dict(c=0, h=0, m=0, l=0),
        rel=None,
        fails=[
            "license",
            "security_md",
            "codeowners",
            "dependabot_updates",
            "branch_protection",
            "contributing",
            "sbom",
            "signed_releases",
            "signed_commits",
            "ci_tests_on_pr",
            "readme_badges",
        ],
        unknowns=["code_scanning", "secret_scanning"],
    ),
    dict(
        id="ntfy-bridge",
        conn="gh-main",
        desc="Notification fan-out worker",
        openPRs=2,
        depPRs=1,
        ci="pass",
        alerts=dict(c=0, h=0, m=1, l=0),
        rel=5,
        fails=["cooldown", "changelog"],
        unknowns=["two_fa"],
    ),
    dict(
        id="traefik-conf",
        conn="gh-main",
        desc="Edge routing rules",
        openPRs=1,
        depPRs=0,
        ci="none",
        alerts=dict(c=0, h=0, m=0, l=0),
        rel=None,
        fails=["license", "readme", "description", "readme_badges"],
        unknowns=[],
    ),
    dict(
        id="scorecard-exp",
        conn="gh-labs",
        desc="OSSF Scorecard spike",
        openPRs=1,
        depPRs=1,
        ci="pass",
        alerts=dict(c=0, h=0, m=1, l=0),
        rel=None,
        fails=[
            "license",
            "security_md",
            "codeowners",
            "branch_protection",
            "binary_artifacts",
            "dangerous_workflow",
            "readme_badges",
        ],
        unknowns=["two_fa"],
    ),
    dict(
        id="webhook-lab",
        conn="gh-labs",
        desc="Webhook receiver experiments",
        openPRs=2,
        depPRs=1,
        ci="fail",
        alerts=dict(c=0, h=1, m=0, l=0),
        rel=14,
        fails=["cooldown"],
        unknowns=[],
    ),
    dict(
        id="plex-grotesk",
        conn="gh-labs",
        desc="Type tokens playground",
        openPRs=0,
        depPRs=0,
        ci="pass",
        alerts=dict(c=0, h=0, m=0, l=1),
        rel=None,
        fails=["license", "description", "templates", "contributing", "sbom", "readme_badges"],
        unknowns=[],
    ),
    dict(
        id="backup-scripts",
        conn="gitea",
        desc="Restic backup cron",
        openPRs=0,
        depPRs=0,
        ci="none",
        alerts=dict(c=0, h=0, m=0, l=0),
        rel=None,
        fails=["license", "branch_protection", "cooldown", "contributing", "sbom"],
        unknowns=[
            "secret_scanning",
            "code_scanning",
            "dep_review",
            "binary_artifacts",
            "signed_commits",
        ],
    ),
    dict(
        id="lan-dns",
        conn="gitea",
        desc="Internal DNS records",
        openPRs=1,
        depPRs=0,
        ci="pass",
        alerts=dict(c=0, h=0, m=0, l=0),
        rel=None,
        fails=["readme", "license", "signed_releases", "sbom"],
        unknowns=["secret_scanning", "code_scanning", "binary_artifacts", "signed_commits"],
    ),
]

AUDIT: list[_Audit] = [
    dict(
        t="4m ago",
        repo="get2know-web",
        check="Description & topics set",
        conn="gh:get2knowio",
        result="Settings applied",
    ),
    dict(
        t="1h ago",
        repo="ntfy-bridge",
        check="LICENSE present",
        conn="gh:get2knowio",
        result="PR #138 merged",
    ),
    dict(
        t="yesterday",
        repo="hola",
        check="Dependabot alerts",
        conn="gh:get2knowio",
        result="Settings applied",
    ),
]


def _ago(text: str) -> timedelta:
    """Turn a prototype display string ('2m ago' / '1h ago' / 'yesterday') into a real
    timedelta. The demo then seeds honest, *aging* timestamps (rendered back through
    ``format_relative``) instead of frozen hardcoded strings (Constitution VIII)."""
    text = text.strip().lower()
    if text == "yesterday":
        return timedelta(hours=26)
    token = text.split()[0]  # "12m", "1h", "3d"
    try:
        value, unit = int(token[:-1]), token[-1]
    except ValueError:
        return timedelta()
    return {
        "m": timedelta(minutes=value),
        "h": timedelta(hours=value),
        "d": timedelta(days=value),
    }.get(unit, timedelta())


async def backfill_demo_facts(session: AsyncSession) -> int:
    """Bring demo-fixture repos stored by an older release up to the fixture (spec 018, v3).

    A demo connection is never synced (``SyncService`` skips it) and the demo provider returns
    the stored snapshot, so what an upgrade adds would never arrive on its own:

    - a repo stored without any facts (NULL ``traits``, from before spec 018) would read
      *awaiting evaluation* forever: it gets the fixture's facts;
    - a repo stored with facts but without one a later catalog added (``public``, catalog v3)
      would read its public-only checks *applicability undetermined* forever: the missing
      facts are merged in, recorded ones untouched;
    - a check the catalog added since (``private_vulnerability_reporting``) is neither
      evaluated nor unknown in the stored row: it gets the fixture's simulated determination
      (evaluated, or its fixture unknown and reason), never a pass by omission.

    The facts are the fixture's own, the same :func:`seed_if_empty` writes on a fresh install,
    and only for a repo that IS a fixture on a demo connection: a live connection's facts come
    from its next sync, never from here. Idempotent. Commits when it wrote; returns how many
    repos it changed.
    """
    fixtures = {(r["conn"], r["id"]): r for r in REPOS}
    rows = (
        await session.execute(
            select(RepoRow, ConnectionRow.provider_type)
            .join(ConnectionRow, ConnectionRow.id == RepoRow.connection_id)
            .where(ConnectionRow.is_demo.is_(True))
        )
    ).all()
    changed = 0
    for row, provider_type in rows:
        fixture = fixtures.get((row.connection_id, row.id))
        if fixture is None:
            continue
        touched = False
        seeded = _seed_traits(fixture, provider_type)
        if row.traits is None:
            row.traits = seeded
            touched = True
        elif missing := {k: v for k, v in seeded.items() if k not in row.traits}:
            row.traits = {**row.traits, **missing}
            touched = True
        if isinstance(row.evaluated, list):
            evaluated, unknowns, reasons = _seed_determinations(fixture, provider_type)
            known = set(row.evaluated) | set(row.unknowns or []) | set(row.fails or [])
            new_evaluated = [c for c in evaluated if c not in known]
            new_unknowns = [c for c in unknowns if c not in known]
            new_fails = [c for c in fixture["fails"] if c not in known]
            if new_evaluated or new_unknowns:
                row.evaluated = sorted(set(row.evaluated) | set(new_evaluated))
                row.fails = [*(row.fails or []), *new_fails]
                row.unknowns = sorted(set(row.unknowns or []) | set(new_unknowns))
                row.unknown_reasons = {
                    **(row.unknown_reasons or {}),
                    **{c: reasons[c] for c in new_unknowns},
                }
                touched = True
        changed += touched
    if changed:
        await session.commit()
    return changed


async def seed_if_empty(session: AsyncSession) -> bool:
    """Idempotent: populate fixtures only when the connections table is empty.

    Returns True if seeding happened.
    """
    count = (await session.execute(select(func.count()).select_from(ConnectionRow))).scalar() or 0
    if count:
        return False

    now = datetime.now(UTC)
    for c in CONNECTIONS:
        session.add(
            ConnectionRow(
                id=c["id"],
                label=c["label"],
                provider_type=c["provider_type"],
                scope=c["scope"],
                auth_mode=c["auth_mode"],
                granted_capabilities=[cap.value for cap in c["caps"]],
                # Demo fixtures are marked so only they reach the offline simulator (#205).
                is_demo=True,
                # Real, staggered sync times (computed from the fixture's relative offset)
                # so the demo shows honest, aging "synced …" values, not frozen strings.
                last_sync_at=now - _ago(c["sync"]),
                created_at=now,
            )
        )
    provider_of = {c["id"]: c["provider_type"] for c in CONNECTIONS}
    for r in REPOS:
        a = r["alerts"]
        evaluated, unknowns, reasons = _seed_determinations(r, provider_of[r["conn"]])
        session.add(
            RepoRow(
                id=r["id"],
                connection_id=r["conn"],
                description=r["desc"],
                default_branch="main",
                open_prs=r["openPRs"],
                bot_prs=r["depPRs"],
                ci_status=r["ci"],
                alerts={"critical": a["c"], "high": a["h"], "moderate": a["m"], "low": a["l"]},
                release_pending_days=r["rel"],
                fails=r["fails"],
                unknowns=unknowns,
                evaluated=evaluated,
                unknown_reasons=reasons,
                traits=_seed_traits(r, provider_of[r["conn"]]),
                last_evaluated_at=now,
            )
        )
    for entry in AUDIT:
        session.add(
            AuditRow(
                timestamp=now - _ago(entry["t"]),
                connection_label=entry["conn"],
                actor="paul",
                repo_id=entry["repo"],
                check_label=entry["check"],
                result=entry["result"],
                pr_url=None,
            )
        )
    if await session.get(PolicyRow, "default") is None:
        p = default_policy()
        session.add(
            PolicyRow(
                id=p.id,
                name=p.name,
                entries=[e.model_dump() for e in p.entries],
                catalog_version=p.catalog_version,
            )
        )

    await session.commit()
    return True
