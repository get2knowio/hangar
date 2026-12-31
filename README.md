<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/hangar-wordmark-on-dark.png">
  <img alt="Hangar" src="docs/brand/hangar-wordmark-transparent.png" width="360">
</picture>

# Hangar

<!-- Badges -->
[![Latest release](https://img.shields.io/github/v/release/get2knowio/hangar)](https://github.com/get2knowio/hangar/releases/latest)
[![CI](https://github.com/get2knowio/hangar/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/get2knowio/hangar/actions/workflows/ci.yml)
[![CodeQL](https://github.com/get2knowio/hangar/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/get2knowio/hangar/actions/workflows/codeql.yml)
[![Security policy](https://img.shields.io/badge/security-policy-blue)](SECURITY.md)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)
<!-- /Badges -->

**Hangar** is a self-hosted, single-operator *fleet control plane* for your repositories. It
gathers every repository from one or more provider connections into one dashboard, scores each
against a declarative best-practice **policy** of 35 checks, and lets you fix hygiene drift in
place — every content change delivered as a **pull request, never a push**.

The beta targets GitHub.com through a GitHub App. GitHub Enterprise Server, personal access
tokens, GitHub Enterprise Cloud with data residency (`*.ghe.com`) and Gitea are implemented too.
Every path — the GitHub App one included — is still classified **experimental**: implemented
and tested against simulated providers, not yet run against a real one. Hangar runs as one
container behind your own login (a forward-auth reverse proxy or OIDC) on a modest homelab
host.

**Status: beta, released as 0.5.4.** Read [Status and versions](#status-and-versions)
before installing. Source: <https://github.com/get2knowio/hangar> · License: GNU AGPLv3
([LICENSE](LICENSE)).

---

## Is Hangar for you?

**A good fit if you** maintain a portfolio of repositories on GitHub (or, experimentally, GHES
or Gitea), want one standing answer to *what needs my attention* and *is every repository
configured the way I decided*, and are comfortable running a Docker container behind your own
reverse proxy or identity provider.

**Not a fit if you need**: a hosted service; several users with roles (Hangar has one
operator); automatic, unattended changes across the fleet (every fix is operator-triggered and
bulk writes are off by default); a code-quality or vulnerability scanner (Hangar reads the
signals your provider already exposes); or support you can rely on today for Postgres,
GitHub Enterprise or Gitea (all experimental).

What it does **not** do: push to a default branch, store your source code, or use your git
provider as its login. What it has **not** proven yet: any run against a real provider — see
[known limitations](docs/known-limitations.md).

---

## Status and versions

| | |
|---|---|
| Newest published release | **0.5.4** (2026-12-31), `ghcr.io/get2knowio/hangar:0.5.4@sha256:3235d2e25fc6972c51ec8eb9e8a26b73ea684c30a9531f869f87fdcb71b2655c`, through the gated, signed release pipeline; its [GitHub Release](https://github.com/get2knowio/hangar/releases/tag/v0.5.4) carries the release record and the verify commands. The previous release is 0.5.3 (`sha256:d73691929f500209f2a14289af43c299eee0cef656c9fda5250dd510d6394cbc`) |
| These docs describe | the `main` branch; anything under `[Unreleased]` in the [CHANGELOG](CHANGELOG.md) is not in 0.5.4 yet |
| Upgrading from 0.5.3 | A drop-in upgrade: 0.5.4 adds no migration (the schema stays at `a7d3e9b1c5f2`), so the start logs `schema.migrate.current`, takes no pre-migration backup and writes no score-history entry. Read 0.5.4 in the [CHANGELOG](CHANGELOG.md) first. It adds `HANGAR_AGENT_AUTH`, which defaults to `tokens`, so an install that does not set it behaves as before; `platform` is for a Hangar behind an authenticating platform (an MCP gateway or identity-aware proxy), which then issues no agent tokens and accepts only `HANGAR_AGENT_SERVICE_TOKEN` on `/mcp` and `/api/v1/agent/`. It also adds a stored scope for the service token on Providers → Agent access (an install that stores none keeps following `HANGAR_AGENT_SERVICE_TOKEN_VERIFY`) and the service-token budgets `HANGAR_AGENT_PLATFORM_RATE_LIMIT` and `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET`. |
| Upgrading from 0.5.2 or 0.5.1 | You can go straight to 0.5.4. 0.5.3 added one migration (`a7d3e9b1c5f2`, an empty `install_settings` table), so the first start takes a pre-migration backup and migrates; it writes no score-history entry. Read 0.5.4 and 0.5.3 in the [CHANGELOG](CHANGELOG.md) first, and from 0.5.1 the 0.5.2 entries as well (0.5.1 to 0.5.2 changed no schema). 0.5.3 added an **Agent access (MCP)** switch in Hangar: an install where nobody uses it behaves as before, but once a choice is stored it wins over `HANGAR_AGENT_ACCESS`. It also added the optional read-only `HANGAR_AGENT_SERVICE_TOKEN`, a limit on failed bearer authentication on `/mcp` and `/api/v1/agent/`, and `HANGAR_FORWARDED_ALLOW_IPS`, which replaces uvicorn's own `FORWARDED_ALLOW_IPS` (that variable no longer has any effect). |
| Upgrading from 0.5.0 | You can go straight to 0.5.4: CI rehearses the upgrade from 0.5.0 to the current image ([upgrade and rollback](docs/operations/upgrade-rollback.md)). Read the **Checks** entry of 0.5.1 and the 0.5.3 and 0.5.4 entries in the [CHANGELOG](CHANGELOG.md) first: the `private_vulnerability_reporting` check (catalog version 3, so it starts in preview and is scored nowhere until accepted), and `secret_scanning` and `dep_review` counting only on public repositories. The upgrade migrates the database (migrations `c6d2a8e4f1b7` and `a7d3e9b1c5f2`; a pre-migration backup is taken first), an install with a stored policy gets one score-history entry announcing the rule change, a snapshot stored before the upgrade reads *awaiting evaluation* until the repository's next sync records whether it is public, and scores then move for private repositories that were scored on secret scanning or the dependency-review workflow. |
| Upgrading from 0.4.0 | You can go straight to 0.5.4: CI rehearses the upgrade from 0.4.0 to the current image ([upgrade and rollback](docs/operations/upgrade-rollback.md)). Read the **Upgrade notes** of 0.5.0, the **Checks** entry of 0.5.1 and the 0.5.3 and 0.5.4 entries in the [CHANGELOG](CHANGELOG.md) first; 0.5.0 added checks that do not apply to a repository leaving its score (with per-repository overrides), `lockfile` for Go, Ruby, PHP and Pipenv, a repository with no CI failing `ci_workflow_green`, and credential rejections on remediation writes. The upgrade applies the three migrations and writes two score-history entries announcing the rule changes. |
| Upgrading from 0.3.11 | You can go straight to 0.5.4: CI rehearses the upgrade from 0.3.11 to the current image ([upgrade and rollback](docs/operations/upgrade-rollback.md)). Read the **Upgrade notes** of 0.4.0 and 0.5.0, the **Checks** entry of 0.5.1 and the 0.5.3 and 0.5.4 entries in the [CHANGELOG](CHANGELOG.md) first; 0.4.0 added the `HANGAR_ACCESS_MODE` selector and its startup checks, provider-verified remediation, safe bulk remediation, agent access over MCP and the agent fix workflow, and backup/upgrade tooling. If you stay on 0.3.11, follow [its own README](https://github.com/get2knowio/hangar/blob/v0.3.11/README.md). |
| Image tags | `latest`, `0` and `0.5` point at 0.5.4; `0.5.3`, `0.5.2`, `0.5.1` and `0.5.0` stay on their own digests, `0.4` points at 0.4.0 and `0.3` at 0.3.11. 0.4.0, 0.5.0, 0.5.1, 0.5.2, 0.5.3 and 0.5.4 are signed ([verify them](docs/release/image-verification.md)); 0.3.11 and earlier are unsigned. Pin a version **and** digest. |
| Beta scope and evidence | the maintainer's recorded scope decision and the per-claim evidence: [release ledger](docs/release/LEDGER.md) |

The beta's **support matrix** (every path *experimental* or *deferred*; none *supported* until
it has been run against a real provider and recorded) is in the
[operator guide](docs/operator-guide.md#support-matrix). Changes per version are in the
[CHANGELOG](CHANGELOG.md); current gaps are in [known limitations](docs/known-limitations.md).

---

## See it

Screenshots of the current `main` build running with the offline **demo data**
(`HANGAR_SEED_DEMO_DATA=true`) — sample fixtures, not a real fleet; the demo connections are
labelled *Demo* on the Providers screen.

| Fleet overview | Repository detail |
|---|---|
| ![Fleet overview with demo data: open PRs, CI failing, security alerts, compliance and a needs-attention list](docs/images/overview.png) | ![Repository detail with demo data: score breakdown, open pull requests, CI and the per-check findings with their fix tier](docs/images/repo-detail.png) |
| **Scorecard** | **Providers & access** |
| ![Scorecard with demo data: the repository by check matrix](docs/images/scorecard.png) | ![Providers and access with demo data: the evaluation-mode warning and three demo connections](docs/images/providers.png) |

---

## Running Hangar

Hangar ships as a multi-arch image, [`ghcr.io/get2knowio/hangar`](https://github.com/get2knowio/hangar/pkgs/container/hangar),
and runs as a single Docker Compose stack.

1. **First run**: the [quickstart](docs/quickstart.md) takes you from an empty host to the
   running UI.
2. **Pin the image** by version and digest (`HANGAR_IMAGE=ghcr.io/get2knowio/hangar:<version>@sha256:<digest>`);
   never deploy `latest` — see [Status and versions](#status-and-versions) and
   [Install a pinned image](docs/operator-guide.md#install-a-pinned-image).
3. **Before exposing it to a network**, choose an access mode (`forward-auth` or `oidc`) and set
   `HANGAR_SECRET_KEY`. The example Compose file starts in `disabled` mode — **no access
   control** — published on `127.0.0.1` only.
4. **Everything else** — authentication, connecting providers and their permissions, what is
   stored and sent, webhooks, polling limits, backup, upgrade, uninstall and troubleshooting —
   is in the [**operator guide**](docs/operator-guide.md); every setting is in the
   [configuration reference](docs/configuration.md).

Developing Hangar instead? See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Why Hangar

A maintainer running a portfolio of repos has no standing, fleet-level answer to two
recurring questions:

1. **What needs my attention right now?** Open PRs piling up, dependency-bot PRs waiting to
   merge, failing CI on `main`, security alerts by severity, repos with unreleased commits
   sitting too long. Today that's *N* browser tabs and tribal memory.
2. **Is the fleet configured the way I want it to be?** Is Dependabot on everywhere? Is the
   update cooldown set? Is release-please wired up? Is branch protection on `main`? Is there
   a LICENSE, a SECURITY.md, CODEOWNERS? These best practices are decided once and then
   **drift silently** as repos are created and forgotten.

You can answer (2) for a *moment in time* with a one-shot script that configures cooldowns
and Dependabot across an org. That's the right *action* but the wrong *lifecycle*: a one-shot
run doesn't persist, doesn't re-check, and doesn't catch the next repo. **Hangar turns that
one-shot into a standing control plane** — continuous visibility, a declarative definition of
"good," and a path to fix what's drifted.

---

## How it works

```
 connect a provider ──▶ poll & interrogate ──▶ score against policy ──▶ remediate (PR-first)
 (GitHub App / token)   (background, cached,    (35-check catalog,       (operator-triggered,
                         rate-limit budgeted)    pass/fail/unknown)        audit-logged)
```

- **Reads never hit the provider live.** A background poller interrogates each repo and stores a
  normalized snapshot; page loads read the cache and evaluate the catalog. The poller spends at
  most a configurable share of the provider's hourly quota and keeps the rest in reserve. Most
  GitHub reads are conditional (ETag), but an unchanged poll is **not** free: one
  quota-consuming request per unchanged repository in the mocked measurement, plus one per read
  that answers 404 (an unprotected branch, no release), and Gitea sends
  no conditional requests. Real-provider measurement is pending
  ([#225](https://github.com/get2knowio/hangar/issues/225)); the arithmetic is in
  [docs/sync-cost.md](docs/sync-cost.md).
- **Every connection is scoped and attributed.** Repos, findings, and remediations always
  carry their originating provider connection — two same-named repos across connections never
  collide.
- **Honest state.** A signal Hangar can't determine (missing scope, or a platform that has no
  equivalent) is reported as `unknown` — never a fabricated pass or fail. A fix counts only
  when a fresh provider read passes it: a click, a merged PR or an accepted settings write is
  recorded as evidence, never as a pass (simulated fixes exist only on demo connections).
  A check that does not fit a repository (no Dockerfile to pin, no releases to sign) is
  **not applicable** there — out of the score, never a pass — decided from facts the sync
  already reads, or by an operator override with a reason
  ([docs/scoring.md](docs/scoring.md#applicability)).

The **core concepts** are deliberately platform-neutral so GitHub and Gitea map onto the same
vocabulary: a **Fleet** is the union of watched repos; a **Provider connection** is one
configured credential + scope; a **Check** is one evaluable rule; a **Policy** is an ordered
set of checks; a **Finding** is one check evaluated against one repo; a **Remediation** is the
action that resolves it. How a score is computed, with worked examples:
[operator guide → Scoring examples](docs/operator-guide.md#scoring-examples).

---

## What Hangar validates — the check catalog

Hangar evaluates a fleet-wide **policy** of **35 checks** (2 in preview), grouped into five areas. Each check
declares a **remediation tier** — how far Hangar can go toward fixing it — evaluated *per
connection*, since a provider may support auto-correction on one platform and only a deep-link
on another:

| Tier | Badge | What Hangar does |
|------|-------|------------------|
| **Report** | `Report` | Surfaces the finding and its evidence. No action to take on Hangar's side. |
| **Deep-link** | `Deep-link` | Sends you straight to the exact settings page to fix it — used when Hangar can't safely synthesize the change. |
| **PR** | `API · PR` | Opens a fix **pull request** (adds a config/file). Human-triggered, idempotent, never a push. |
| **API** | `API` | Applies a **scoped settings change** via the provider API (e.g. toggling a repo setting). |

Write tiers always **degrade gracefully**: a check whose native tier is PR or API collapses to
deep-link, then report, when a connection lacks the capability (a read-only connection, or a
platform without that setting).

### Supply chain
| Check | Tier | Passes when |
|-------|------|-------------|
| **Dependabot alerts enabled** | `API` | [Dependabot alerts](https://docs.github.com/en/code-security/dependabot/dependabot-alerts) are turned on for the repo. |
| **Dependabot security updates enabled** | `API` | [Security updates](https://docs.github.com/en/code-security/dependabot/dependabot-security-updates) are on and not paused, so a vulnerable dependency gets a fix PR rather than just an alert. |
| **Version updates configured** | `API · PR` | A [**Dependabot**](https://docs.github.com/en/code-security/dependabot/dependabot-version-updates) (`.github/dependabot.yml`) *or* [**Renovate**](https://docs.renovatebot.com/) (`renovate.json`, `.renovaterc`, …) update config is present. |
| **Update cooldown ≥ target** | `API · PR` | An update cooldown is configured to the target (default **7 days**) — Dependabot `cooldown` or Renovate `minimumReleaseAge`. |
| **Lockfile present** | `Report` | A dependency lockfile is committed. |
| **Dependency review workflow present** | `Deep-link` | The [dependency-review action](https://github.com/actions/dependency-review-action) is wired into CI. (Whether the dependency graph it needs is enabled is the next check.) *Public repositories only* — on a private one the action needs a paid add-on (see [Public vs private repositories](docs/scoring.md#public-vs-private-repositories)). |
| **Dependency graph enabled** | `Deep-link` | The [dependency graph](https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/about-the-dependency-graph) answers a dependency-review comparison, so the dependency-review workflow can actually run. `unknown` on a private or forked repo, where GitHub's refusal does not say whether the graph is off. |
| **Actions pinned to SHA** | `Deep-link` | Workflows [pin actions to immutable commit SHAs](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions), not mutable tags. |
| **SBOM generated** | `Report` | A [software bill of materials](https://www.cisa.gov/sbom) is committed or emitted by a workflow (CycloneDX/SPDX/syft). |
| **No committed binaries** | `Report` | No executable/compiled [binary artifacts](https://github.com/ossf/scorecard/blob/main/docs/checks.md#binary-artifacts) are committed to the repo. |
| **Docker base images pinned** | `Report` | Dockerfile `FROM` lines pin base images by `@sha256` digest, not a mutable tag ([best practices](https://docs.docker.com/build/building/best-practices/)). |

### Release
| Check | Tier | Passes when |
|-------|------|-------------|
| **release-please configured** | `API · PR` | A [release-please](https://github.com/googleapis/release-please) manifest/config is present. |
| **Conventional commits enforced** | `Deep-link` | A [commitlint](https://commitlint.js.org/) config or PR-title-lint workflow enforces [conventional commits](https://www.conventionalcommits.org/). |
| **CHANGELOG automated** | `Report` | A CHANGELOG / automated release notes exist. |
| **Release health / commit age** | `Report` | The latest release isn't lagging too far behind `main`. |
| **CI workflow green on default** | `Report` | Default-branch CI is configured and passing. |
| **CI runs on pull requests** | `Report` | At least one workflow is triggered [on `pull_request`](https://github.com/ossf/scorecard/blob/main/docs/checks.md#ci-tests) so CI gates PRs. |
| **Releases signed / provenance** | `Report` | Releases are signed or carry build provenance ([SLSA](https://slsa.dev/), cosign/sigstore). |

### Governance
| Check | Tier | Passes when |
|-------|------|-------------|
| **Branch protection on default** | `Deep-link` | A [protection ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches) guards the default branch. |
| **CODEOWNERS present** | `API · PR` | A [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners) file exists. |
| **Default branch = main** | `Report` | The default branch is `main`. |
| **Signed commits required** | `Deep-link` | The default branch requires [signed commits](https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification). |

### Security
| Check | Tier | Passes when |
|-------|------|-------------|
| **SECURITY.md present** | `API · PR` | A [SECURITY.md](https://docs.github.com/en/code-security/getting-started/adding-a-security-policy-to-your-repository) policy exists. |
| **Secret scanning + push protection** | `Deep-link` | [Secret scanning](https://docs.github.com/en/code-security/secret-scanning) and push protection are enabled. *Public repositories only* — on a private one it is a paid add-on (see [Public vs private repositories](docs/scoring.md#public-vs-private-repositories)). |
| **Private vulnerability reporting enabled** | `API` | *Preview (catalog v3).* [Private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/working-with-repository-security-advisories/configuring-private-vulnerability-reporting-for-a-repository) is on, so a reporter has a private channel instead of a public issue. Public repositories only (GitHub offers it nowhere else); `unknown` on Gitea. |
| **Code scanning (CodeQL)** | `Deep-link` | A [CodeQL](https://codeql.github.com/) / code-scanning workflow is configured. |
| **Org 2FA required** | `Deep-link` | The owning org [enforces two-factor auth](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-two-factor-authentication-for-your-organization). |
| **Workflow permissions least-privilege** | `Deep-link` | [`GITHUB_TOKEN`](https://docs.github.com/en/actions/security-for-github-actions/security-guides/automatic-token-authentication) isn't left at write-all; a least-privilege permissions block is set. |
| **No dangerous workflow patterns** | `Report` | No workflow has a script-injection or untrusted-checkout ([pwn-request](https://securitylab.github.com/resources/github-actions-preventing-pwn-requests/)) pattern. |

### Project meta
| Check | Tier | Passes when |
|-------|------|-------------|
| **LICENSE present** | `API · PR` | A [LICENSE](https://choosealicense.com/) file is at the repo root. |
| **README present** | `Report` | A README exists. |
| **Description & topics set** | `Deep-link` | The repo has a description and topics. |
| **Issue / PR templates** | `API · PR` | [`.github/ISSUE_TEMPLATE`](https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests) (and/or PR template) exists. |
| **CONTRIBUTING present** | `API · PR` | A [CONTRIBUTING](https://docs.github.com/en/communities/setting-up-your-project-for-healthy-contributions/setting-guidelines-for-repository-contributors) guide exists (root, `.github/`, or `docs/`). |
| **README badge block** | `Report` | *Preview (catalog v2).* The README has a `<!-- Badges -->` block under the title with [badges](https://shields.io/) in order — latest release, CI, CodeQL, coverage, security policy, license, then stack-specific (MSRV for Rust) — each agreeing with Hangar's own findings for the repo. No vanity or hard-coded status badges. |

> **New checks start in preview.** The catalog is versioned. A check added after your policy
> was last reviewed is evaluated and its findings are shown, failures included, but it counts
> toward no score until you accept it. You can accept it for the whole install, for one policy,
> or for individual repos, and you see which scores move before you confirm. Upgrading Hangar
> never changes a score by itself. See [`docs/scoring.md`](docs/scoring.md#catalog-versions-and-preview-checks).

> **Checks are data.** The catalog lives in `backend/src/hangar/domain/checks/` — adding or
> changing a rule is a data edit there, never dashboard code. **Detection** (which repos
> pass / fail / unknown) is done by the provider adapters from read-only interrogation.
> Every check's id, per-provider observation, required grant, fallback and action are generated
> from the registry into [`docs/checks.md`](docs/checks.md); how a score is computed and traced is
> [`docs/scoring.md`](docs/scoring.md).

---

## Repo-level overrides — `.hangar.json`

Not every check applies to every repo, and a deliberate gap shouldn't drag a repo's score
forever. A watched repo can carry a `.hangar.json` at the **root of its default branch** to
tell Hangar how to treat it. Today it supports one thing: **ignoring checks** the repo
intentionally doesn't satisfy.

```json
{
  "version": 1,
  "ignore": [
    { "check": "dependabot_alerts", "reason": "Internal tool, no external deps" },
    "code_scanning"
  ]
}
```

- Each `ignore` entry is either an object `{ "check": "<id>", "reason": "<optional>" }` or a
  bare `"<id>"` string. `check` must be a catalog check **id** (the `id="…"` in the catalog,
  e.g. `dependabot_alerts`, `cooldown`, `branch_protection`); unknown ids are ignored.
- A suppressed check is shown **honestly** — it renders as `⊘ Suppressed` (with your reason as
  its evidence), offers no remediation, and is **excluded from the score denominator**: it
  neither passes nor fails, so the repo is neither penalized *nor* credited for it. Repo detail
  reads e.g. `18/20 scored · 2 suppressed`.
- Reading the file needs the connection's **file-read** capability; a connection without it
  simply sees no suppressions (nothing is guessed). Malformed JSON is ignored safely — the repo
  is still interrogated. Suppressions are picked up on the **next sync** after you commit the
  file, and the check is re-scored when you remove it.

How suppressions are validated and re-evaluated, and how they change the score:
[docs/scoring.md](docs/scoring.md).

This keeps the score meaningful: it reflects the checks you've actually decided *should* apply
to a given repo, per repo, in version control — not a blanket global waiver.

Suppression is distinct from **not applicable**: Hangar decides on its own that a check does
not apply where the repository's facts say so (for example `pinned_deps` without a Dockerfile),
and an operator can override that in Hangar with a reason. A suppression is your repo's own
opt-out and always wins; see [docs/scoring.md](docs/scoring.md#applicability).

---

## Providers

| Provider | Beta classification | Notes |
|---|---|---|
| **GitHub.com** via a GitHub App | experimental; the beta's included path | The built-in **Connect with GitHub** flow creates *your own* least-privilege GitHub App — no tokens to paste — or bring your own App. |
| GitHub personal access token | experimental | Only mocked coverage. |
| GitHub Enterprise Server | experimental | Host derivation and one mocked flow; no GHES version run. |
| GitHub Enterprise Cloud with data residency (`*.ghe.com`) | experimental | Tenant and API host detection with mocked tests; no App flow tested against a `*.ghe.com` host and no tenant run. |
| **[Gitea](https://about.gitea.com/)** | experimental | The same 35-check catalog, scorecard and PR-first remediation apply. Signals OSS Gitea has no equivalent for (alerts, dependency graph, secret/code scanning, private vulnerability reporting, workflow permissions, org 2FA) report `unknown`. No conditional requests; no real Gitea version run. |

"Experimental" means implemented and tested against simulated providers only. Connecting each
provider, the permissions each check needs, webhooks and Enterprise hosts:
[docs/connecting.md](docs/connecting.md) and the
[operator guide](docs/operator-guide.md#connect-a-provider-and-grant-permissions).

---

## Security posture

- **Fail-closed by default.** Hangar refuses to start unless an access mode is chosen; webhook
  receivers refuse deliveries when no HMAC secret is set; credential paths refuse to act
  anonymously or half-configured.
- **Identity is decoupled from your provider credentials.** Access is enforced at the homelab
  edge via **forward-auth** ([Traefik](https://traefik.io/traefik/) + [Authentik](https://goauthentik.io/) reference) or by Hangar acting as an **OIDC**
  client against your own IdP. A git provider is never the login.
- **Least-privilege, encrypted at rest.** Write scopes are requested only for writable
  connections; stored credentials (App keys, tokens, webhook secrets) are Fernet-encrypted with
  `HANGAR_SECRET_KEY`.
- **Remediation is PR-first.** Content changes are always pull requests — Hangar never pushes
  or force-pushes — and every correction is operator-triggered and written to an audit log.

These are tested against simulated providers on every pull request; the packaged run against a
real proxy and IdP is pending ([#209](https://github.com/get2knowio/hangar/issues/209)). Details:
[operator guide → Authentication](docs/operator-guide.md#authentication) and
[data stored and sent](docs/operator-guide.md#data-stored-and-data-sent). Reporting a
vulnerability: [SECURITY.md](SECURITY.md).

---

## Documentation

| For | Read |
|---|---|
| Running Hangar | [Operator guide](docs/operator-guide.md) · [Quickstart](docs/quickstart.md) · [Configuration reference](docs/configuration.md) · [Connecting providers](docs/connecting.md) |
| Operations | [Backup, upgrade, recovery](docs/operations/README.md) · [Verifying an image](docs/release/image-verification.md) · [Sync cost](docs/sync-cost.md) |
| Understanding results | [Scoring](docs/scoring.md) · [Check inventory](docs/checks.md) · [Bulk remediation](docs/remediation-bulk.md) · [Agent access (MCP)](docs/agent-mcp.md) · [Agent fix workflow](docs/agent-workflow.md) |
| What is proven | [Release ledger](docs/release/LEDGER.md) · [Known limitations](docs/known-limitations.md) · [Repository controls review](docs/release/repository-controls.md) · [CHANGELOG](CHANGELOG.md) |
| Developing Hangar | [CONTRIBUTING.md](CONTRIBUTING.md) · design under [`specs/`](specs/001-fleet-control-plane/) · [Product requirements](prd.md) · [Constitution](.specify/memory/constitution.md) |
| Brand | [Wordmark, monogram and palette](docs/brand/README.md) — Deep ink, Ivory, Muted brass, Night flight and supporting colours; usage and contrast rules |

---

## Getting help

| You have | Go to |
|---|---|
| A bug, a wrong result or a docs error | a [bug report](https://github.com/get2knowio/hangar/issues/new?template=bug_report.yml) — public; redact as the form asks |
| An idea or a new check | a [feature request](https://github.com/get2knowio/hangar/issues/new?template=feature_request.yml) |
| A vulnerability, an exposed credential, anything sensitive | **not a public issue** — [SECURITY.md](SECURITY.md) |

Report vulnerabilities privately through GitHub private vulnerability reporting on the
[Security tab](https://github.com/get2knowio/hangar/security); [SECURITY.md](SECURITY.md) has
the details, what to expect and an alternative route that never asks you to post details in
public.

---

## License

Hangar is free software under the **GNU Affero General Public License v3.0** — see
[LICENSE](LICENSE). If you run a modified Hangar for others over a network, the AGPL requires
you to offer them its source. Source code: <https://github.com/get2knowio/hangar>.
