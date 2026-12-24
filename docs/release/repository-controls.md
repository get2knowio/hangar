# Repository controls review (#62)

Hangar asks operators to hold their repositories to a policy. This page applies the same
policy to Hangar's own repository, `get2knowio/hangar`: one row per control from
[#62](https://github.com/get2knowio/hangar/issues/62), plus the reporting and support
settings that spec 015 had to check. Each row records what was observed, how, and when, or that
the reviewer could not see it, and a disposition. Settings that need admin rights to read are
recorded as **not visible**. They are never inferred.

- **Reviewed**: 2026-12-16, against `main` at `1e1858d`, by the spec 015 run. The workflow
  permission and organization 2FA rows were updated on 2026-12-24 from the owner's own
  observation (the owner's `gh`, with admin rights).
- **How**: the GitHub REST API. *Anonymous* means a `curl` with no credentials. *Token* means
  the reviewer's repository-scoped token, which can read the repository but not the organization
  or Actions settings.
- **Dispositions**: `done` means observed in the desired state. `owner action` means observed
  not in the desired state; it needs a repository or organization admin. `unverified` means not
  visible to this reviewer. `changed here` means fixed by this pull request.
- **Owner actions** are collected in [#237](https://github.com/get2knowio/hangar/issues/237).
  This review records no owner decision on the owner's behalf.

## Controls from #62

| Control (check id) | Observed | Disposition | Next |
|---|---|---|---|
| Secret scanning (`secret_scanning`) | `security_and_analysis.secret_scanning.status: "disabled"`. `GET /repos/get2knowio/hangar`, anonymous | owner action | enable it, or record a decision not to ([#237](https://github.com/get2knowio/hangar/issues/237)) |
| Secret-scanning push protection (`secret_scanning`) | `secret_scanning_push_protection.status: "disabled"`. Same request | owner action | as above |
| Default `GITHUB_TOKEN` permission (`workflow_permissions`) | `default_workflow_permissions: "write"`, `can_approve_pull_request_reviews: true`. `GET /repos/{repo}/actions/permissions/workflow`, the owner's `gh`, 2026-12-24 (the spec 015 reviewer was refused this endpoint). Every workflow in `.github/workflows/` declares a top-level `permissions:` block (read from the tree), but the check reads the repository default | owner action | set *Settings → Actions → General → Workflow permissions* to read-only and stop Actions approving pull requests ([#237](https://github.com/get2knowio/hangar/issues/237)) |
| Organization 2FA requirement (`two_fa`) | `two_factor_requirement_enabled: true`. `GET /orgs/get2knowio`, the owner's `gh`, 2026-12-24 (organization endpoints are outside the spec 015 reviewer's scope) | done | — |
| Description and topics (`description`) | description `"Maintain your collection of git repos across providers"`; `topics: []`. Anonymous | owner action | add topics ([#237](https://github.com/get2knowio/hangar/issues/237)) |
| Dependency graph (prerequisite of the dependency-review workflow) | `GET /repos/get2knowio/hangar/dependency-graph/sbom` → **200**, anonymous. The SBOM export is a dependency-graph feature. The *Dependency review* check run **succeeded** on PR #236's head (`check-runs`, token). #62 reported it failing with "not supported" in July | done | — |
| release-please (`release_please`) | `release-please-config.json` and `.release-please-manifest.json` → 404 (contents API, token). Releases are cut by the spec 005 tag-push pipeline ([image-verification.md](image-verification.md)) | suppressed (2026-12-23) | `.hangar.json` records the spec 005 process as the reason; reversible by deleting that entry or by adopting release-please |
| Code scanning (`code_scanning`) | the *Analyze (python)* and *Analyze (javascript-typescript)* CodeQL check runs **succeeded** on `main` at `1e1858d` (`check-runs`, token). The analyses list (`code-scanning/analyses`) is not readable by the reviewer | done (workflow runs); alerts unverified | — |

## Reporting, support and project settings (spec 015)

| Control | Observed | Disposition | Next |
|---|---|---|---|
| Private vulnerability reporting | `GET /repos/get2knowio/hangar/private-vulnerability-reporting` → `{"enabled": false}`, anonymous and with the token | owner action | enable it ([#237](https://github.com/get2knowio/hangar/issues/237)). Until then [SECURITY.md](../../SECURITY.md) says so and routes reporters to a content-free contact-request form |
| SECURITY.md pointed reporters at private reporting | the old SECURITY.md, bug form and issue chooser all linked `security/advisories/new`, which does not work while private reporting is off | changed here | they now link SECURITY.md, which states the observed state |
| Issue chooser "Question or discussion" link | `has_discussions: false`, anonymous. The link led nowhere | changed here | removed; replaced by a link to the operator guide |
| Issue forms | `bug_report.yml`, `feature_request.yml`, `config.yml` (blank issues disabled). The bug form asked for no access mode or provider and gave no redaction guidance | changed here | bug form asks for version and digest, access mode, provider and deployment, and asks for redaction. A content-free `security_contact.yml` was added. `backend/tests/unit/test_doc_links.py` pins both forms |
| Seven-day acknowledgment (SECURITY.md) | stated since the first SECURITY.md. No responder is named anywhere in the repository | unverified (**open owner decision**) | owner names who acknowledges, or changes the target ([#237](https://github.com/get2knowio/hangar/issues/237)). Ledger claim `SECURITY-ACK` |
| Supported-version policy | the old policy said "only the latest published image" while `latest` does not point at the newest release | changed here | the policy now names version tags; no backports; pre-1.0 |
| License | `license.spdx_id: "AGPL-3.0"`, anonymous. The README said only "See repository for license details" | changed here | README names the AGPLv3 and links LICENSE and the source |
| Branch protection on `main` (`branch_protection`) | protected. Required checks `Backend` and `Frontend` (strict, up to date), conversation resolution on, force pushes and deletions off. 0 required approvals, admins not enforced, signed commits not required. `GET /repos/{repo}/branches/main/protection`, token | done (protection on). Signed commits and approvals: owner decision, not raised by #62 | — |
| CODEOWNERS, CONTRIBUTING, LICENSE, README, PR template | present (`community/profile`, token) | done | — |
| Dependabot security updates | `dependabot_security_updates.status: "enabled"`, anonymous | done | — |
| Image tags | `python scripts/release_ledger.py compare`, anonymous, 2026-12-16: `latest`, `0` and `0.3` → `sha256:44449ec0…`; `0.3.11` → `sha256:fd57a43e…` (does not match) | owner action (existing [#216](https://github.com/get2knowio/hangar/issues/216)) | the docs pin version + digest and say `latest` is unreliable |

## Links and commands, checked as an unauthenticated reader

**Relative links and anchors.** `python scripts/check_links.py` checks every relative link and
anchor in the published Markdown. It found 0 broken across all published Markdown files,
offline. It runs on every pull request through `backend/tests/unit/test_doc_links.py`.

**Absolute links.** `python scripts/check_links.py --external` was run with no token in the
environment. The script sends no `Authorization` header. From the reviewer's sandbox, 17 links
were ok and 0 were broken, but **38 could not be checked**: the sandbox's egress proxy does not
reach most third-party documentation hosts, and `github.com` answered 403 to scripted requests.
That is not evidence about those links. The authoritative unauthenticated run is the **Docs
links** workflow (`.github/workflows/docs-links.yml`), which runs the same command on a
GitHub-hosted runner with no token. It runs on documentation pull requests and weekly. Only a
404 or 410 fails it.

**Commands.** These documented commands were run with no credentials:

| Command | Where | Result |
|---|---|---|
| `curl https://api.github.com/repos/get2knowio/hangar/private-vulnerability-reporting` | SECURITY.md | `{"enabled": false}` |
| `python scripts/release_ledger.py compare` | [release README](README.md) | ran anonymously; output as in the Image tags row |
| `openssl rand -base64 32 \| tr '+/' '-_'` | operator guide, configuration | produced 44-character keys; each was accepted by `cryptography.fernet.Fernet` (5 of 5) |
| `python scripts/check_links.py` | CONTRIBUTING | exit 0 |

**Not run here.** No Docker daemon is available in the review environment, so these were not
run: the `docker compose` commands, the image verification commands in
[image-verification.md](image-verification.md), and `scripts/ops/backup.sh`. The image start,
upgrade and backup paths are rehearsed by the `Image` workflow on every pull request. The
quickstart's packaged journey belongs to spec 014. A person running these steps from an empty
host is the fresh-host walkthrough ([#237](https://github.com/get2knowio/hangar/issues/237)).
