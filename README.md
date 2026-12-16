# Hangar

**Hangar** is a self-hosted, single-operator *fleet control plane* for your repositories.
It aggregates every repo across one or more provider connections (GitHub today, Gitea
designed-for) into one dashboard, scores each repo against a declarative best-practice
**policy**, and lets you remediate hygiene drift in place — every content change delivered
as a **pull request, never a push**.

It is provider-agnostic at its core, fail-closed behind a reverse-proxy SSO layer, and
built to run as a single Docker Compose stack on a modest homelab host.

## Running Hangar

Hangar ships as a prebuilt multi-arch **Docker image** on GHCR —
[`ghcr.io/get2knowio/hangar`](https://github.com/get2knowio/hangar/pkgs/container/hangar) — and
runs as a single Docker Compose stack. The fastest look, no source checkout:

```bash
docker compose -f deploy/docker-compose.example.yml up -d   # then open http://127.0.0.1:8000
```

That boots a no-auth instance bound to loopback — fine for kicking the tyres. **Before exposing
it to a network, set an access mode and a secret key.** The full run modes (local dev, the
Traefik + SSO stack, Postgres) and the complete configuration reference live in
[**CONTRIBUTING.md**](CONTRIBUTING.md).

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
 (GitHub App / token)   (background, cached,    (32-check catalog,       (operator-triggered,
                         ETag-conditional)       pass/fail/unknown)        audit-logged)
```

- **Reads never hit the provider live.** A background poller interrogates each repo with
  conditional (ETag) requests and stores a normalized snapshot; page loads read the cache and
  evaluate the catalog. A poll that finds nothing changed costs no API quota.
- **Every connection is scoped and attributed.** Repos, findings, and remediations always
  carry their originating provider connection — two same-named repos across connections never
  collide.
- **Honest state.** A signal Hangar can't determine (missing scope, or a platform that has no
  equivalent) is reported as `unknown` — never a fabricated pass or fail. A fix counts only
  when a fresh provider read passes it: a click, a merged PR or an accepted settings write is
  recorded as evidence, never as a pass (simulated fixes exist only on demo connections).

The **core concepts** are deliberately platform-neutral so GitHub and Gitea map onto the same
vocabulary: a **Fleet** is the union of watched repos; a **Provider connection** is one
configured credential + scope; a **Check** is one evaluable rule; a **Policy** is an ordered
set of checks; a **Finding** is one check evaluated against one repo; a **Remediation** is the
action that resolves it.

---

## What Hangar validates — the check catalog

Hangar evaluates a fleet-wide **policy** of **32 checks**, grouped into five areas. Each check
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
| **Dependency review workflow present** | `Deep-link` | The [dependency-review action](https://github.com/actions/dependency-review-action) is wired into CI. (Whether the dependency graph it needs is enabled is not verified — [#110](https://github.com/get2knowio/hangar/issues/110).) |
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
| **Secret scanning + push protection** | `Deep-link` | [Secret scanning](https://docs.github.com/en/code-security/secret-scanning) and push protection are enabled. |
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

This keeps the score meaningful: it reflects the checks you've actually decided *should* apply
to a given repo, per repo, in version control — not a blanket global waiver.

---

## Providers

- **GitHub** — the live adapter. Connect in two clicks with the built-in **Connect with
  GitHub** flow (Hangar creates *your own* least-privilege GitHub App — no tokens to paste),
  or bring your own App / PAT. GitHub Enterprise (GHES and GHEC data-residency) is supported.
- **[Gitea](https://about.gitea.com/)** — a first-class provider; because Gitea's REST API is GitHub-shaped, the same
  32-check catalog, scorecard, and PR-first remediation apply. Signals OSS Gitea has no
  equivalent for (alerts, secret/code scanning, workflow-permissions, org 2FA) honestly report
  `unknown` rather than a fabricated result.

Setup for both — including least-privilege scopes, webhooks, and Enterprise hosts — is in
[**CONTRIBUTING.md**](CONTRIBUTING.md#github-app-setup).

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

Details and configuration: [**CONTRIBUTING.md → Choosing an access mode**](CONTRIBUTING.md#choosing-an-access-mode).

---

## Documentation

- [**CONTRIBUTING.md**](CONTRIBUTING.md) — run, configure, develop, and deploy Hangar.
- Design & scope under [`specs/001-fleet-control-plane/`](specs/001-fleet-control-plane/):
  [spec](specs/001-fleet-control-plane/spec.md) ·
  [plan](specs/001-fleet-control-plane/plan.md) ·
  [research](specs/001-fleet-control-plane/research.md) ·
  [data model](specs/001-fleet-control-plane/data-model.md) ·
  [OpenAPI contract](specs/001-fleet-control-plane/contracts/openapi.yaml) ·
  [UI contract](specs/001-fleet-control-plane/contracts/ui-spec.md) ·
  [quickstart](specs/001-fleet-control-plane/quickstart.md).
- [Release qualification](docs/release/README.md) · [evidence ledger](docs/release/LEDGER.md) — what is and is not yet proven for the beta.
- [Product requirements](prd.md) · Governance: [constitution](.specify/memory/constitution.md).

---

## License

See repository for license details.
