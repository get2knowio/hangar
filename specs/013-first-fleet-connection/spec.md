# Feature Specification: First Fleet Connection — least-privilege, honest, qualified per path

**Feature Branch**: `013-first-fleet-connection`

**Created**: 2026-12-16

**Status**: Draft

**Input**: Spec prompt 03 ("Connect a real fleet with least privilege"): specify a first
connection from an empty instance to a read-only GitHub.com fleet — App creation,
installation, return to Hangar, repo selection and first refresh. Explain callback
reachability, permissions by signal and the extra grants each write needs. Cover cancellation,
incomplete installation, expired credentials, reconnect, selection changes and removal.
Qualify bring-your-own App, PAT, Enterprise hosts and a named Gitea version independently.
Show unavailable capabilities without asking for wider access by default. Demonstrate two
connections with the same repo name; prove selecting none, a subset or all has predictable
discovery behavior, a newly eligible repo appears on schedule, and deselection or revocation
removes access and write targets without erasing audit history. Record a real read-only run
per advertised path. Label untested combinations in the UI and guide, and never substitute
simulated data on connection failure.

**Scope rule (batch 6)**: everything provable hermetically or in CI is built and proven here.
Creating Apps/PATs on disposable real accounts and the real read-only run per advertised path
need the owner; that part is a written procedure (`docs/connecting.md` §Qualifying a path), one
owner-evidence issue, and `unverified` ledger entries. Nothing in this spec records a live
result it did not observe.

## Clarifications

### Session 2026-12-16 (unattended; recommended answers auto-accepted)

Grounded against `main` 1e1858d. What exists today: the one-click App manifest flow
(`providers/github/app_flow.py`: `/new` → `/created` → `/installed`), manual PAT/App/Gitea
connections (`POST /providers`), the repo picker (`GET|PUT /providers/{id}/repos`), removal
with App uninstall and retained audit (`DELETE /providers/{id}`), and fail-closed
credential handling (spec 003 #205: a live connection never falls back to the demo provider).

Defects found while grounding (each becomes a requirement and a regression test):

| # | Defect | Where (at 1e1858d) | Effect |
|---|---|---|---|
| D1 | The one-click flow requests write permissions by default | `app_flow.py` `app_new(writable=True)`; SPA link hard-codes `&writable=true` (`ConnectionModals.tsx`) | A "read-only fleet" cannot be connected in one click without granting `contents`/`pull_requests: write` — violates least privilege (Constitution III) |
| D2 | The read-only App manifest omits the permissions the read checks need | `_manifest_permissions` grants no `contents`, `actions` or `pull_requests` read | Every file/workflow/tree/release check and CI status is `unknown` on private repos of a one-click App |
| D3 | The writable manifest omits `administration: write` | same | Settings remediations (Dependabot alerts / security updates) can never succeed on a one-click writable App |
| D4 | Selecting **none** watches **all** | `set_repo_allowlist` / `add_connection` normalize `[]` → `None`; the picker sends `[]` when nothing is checked | The opposite of what the operator chose: every repo is polled |
| D5 | A GitHub-side "selected repositories" install is frozen into Hangar's allowlist; discovery lists `/orgs/{o}/repos` | `_resolve_installation`, `discover_repos` | A repo newly granted to the installation never appears; public org repos not granted to the App are listed |
| D6 | Connection ids are slugs of the label and collide | `connections._slugify` | Same owner on github.com and a GHES host (or the same label twice) → `IntegrityError` 500; reconnecting the same org via the App flow → 500 |
| D7 | Install callback requires `installation_id` and a fresh `state` | `app_installed(installation_id: int = Query(...))` | "Request" installs (org approval pending) 422; GitHub's selection-change redirect (`setup_action=update`) 400s with a JSON body |
| D8 | An uninstalled App / revoked or expired credential looks like "no repos" or a generic provider error | GitHub `_send` maps the token-mint 404 to `_NOT_FOUND`; 401 → generic error; Gitea maps 401 → forbidden | The operator is not told the credential was rejected and how to reconnect |
| D9 | Deselecting a repo keeps its remediation overlay | `prune_repos_outside_allowlist` deletes only `RepoRow` | Re-selecting it later inherits a stale "PR open" state (the authoritative-prune path already drops overlays) |

Q&A (auto-accepted recommended answers):

- **Q1. What does "select none" mean?** → Watch nothing: the selection is stored as an empty
  list, nothing is polled, the dashboard holds no repos for the connection, and the card says
  "none". `null` stays "all" (including repos that become eligible later); a non-empty list is
  a fixed subset (newly eligible repos are NOT added). (FR-010–FR-012)
- **Q2. For a GitHub App installed on "selected repositories", which list is authoritative?**
  → The installation's own grant list (`GET /installation/repositories`). Hangar no longer
  copies the GitHub-side selection into its allowlist; Hangar's allowlist is an optional,
  narrower filter on top. So a repo newly granted on GitHub appears on the next scheduled sync
  and a repo removed from the installation leaves on the next authoritative listing. Existing
  connections keep whatever allowlist they already hold. (FR-013, FR-014)
- **Q3. One-click default access?** → Read-only. The add dialog's "Writable" checkbox (already
  off by default) now also governs the one-click flow; the manifest asks for exactly the
  permissions of the chosen tier. Unavailable capabilities are listed on the card with the
  grant each would need, without a "request more access" call to action. (FR-004–FR-006)
- **Q4. Reconnect (the same host + owner connected again through the App flow)?** → Update the
  existing connection in place: same id, same selection, same history; new installation id and
  credential. A second connection is never created for the same host + owner through the App
  flow. (FR-008)
- **Q5. A selection change made on GitHub returns to Hangar without our `state`. Act on it?**
  → Only to schedule a read-only re-sync of the connection that already holds that
  installation id, then redirect to the SPA with a notice. It never creates or mutates a
  connection without a valid single-use state (CSRF stays fail-closed). An unknown installation
  id is refused. (FR-009)
- **Q6. Expired / revoked credential?** → A new, distinct sync reason `credential_rejected`
  (the provider answered 401, or GitHub refused to mint an installation token with
  401/403/404). Last good snapshots are kept and marked degraded (spec 006); nothing simulated
  is shown; the card offers "Reconnect" (App) or "Replace credential" (PAT/Gitea). Writes are
  not attempted on Hangar's say-so; they reach the provider, which refuses, and spec 009 audits
  the failure. (FR-015, FR-016)
- **Q7. What does "revocation removes access and write targets" mean for a single repo?** → A
  repo removed from an installation (or no longer visible to a PAT) leaves on the next
  authoritative listing together with its remediation overlay — exactly like deselection — so
  it is no longer a single-repo or bulk write target (both resolve targets from snapshots).
  Audit rows are never deleted by deselection, revocation or removal. (FR-017, FR-018)
- **Q8. How are paths qualified?** → A provider-owned qualification table names each advertised
  path (GitHub App one-click on github.com, bring-your-own App, PAT, GHES, GHEC data residency,
  Gitea 1.24) with its hermetic evidence and whether a real read-only run has been recorded.
  Nothing is recorded as live-verified in this spec. The API exposes the table and each card's
  path; the UI and the guide label every path not verified live. (FR-019–FR-021)
- **Q9. Which Gitea version is named?** → Gitea **1.24** (the version the ledger schema already
  uses as its example). A CI job runs the adapter read-only against a real `gitea/gitea:1.24`
  container — genuine provider evidence produced in CI, recorded only if observed passing. It
  does not replace the owner's run on their own instance. (FR-022)
- **Q10. Callback reachability?** → The manifest's callbacks are browser redirects; GitHub never
  connects inbound to Hangar, so a LAN/VPN-only `HANGAR_BASE_URL` works. Webhooks stay off.
  Documented, with how to set `HANGAR_BASE_URL` behind a proxy. (FR-023)

## User Scenarios & Testing *(mandatory)*

### User Story 1 — First read-only connection from an empty instance (Priority: P1)

An operator with an empty instance clicks "Connect with GitHub", creates the App, installs it
on their org choosing all or selected repositories, returns to Hangar, and sees the new
connection with its first refresh landing — read-only, asking for nothing it does not need.

**Why this priority**: it is the product's front door; least privilege is non-waivable.

**Independent Test**: drive `/new` → `/created` → `/installed` with respx-stubbed GitHub;
assert the manifest asks only read permissions, the connection is read-only with no write
capability, the SPA return URL names it, and its first sync lists exactly the installation's
repos.

**Acceptance Scenarios**:

1. **Given** an empty instance, **When** the operator starts the one-click flow without ticking
   "Writable", **Then** the manifest requests only read permissions (metadata, contents,
   administration, actions, pull requests, security events, Dependabot alerts, org members) and
   the connection grants no write capability.
2. **Given** the operator ticked "Writable", **Then** the manifest adds exactly
   `contents`, `pull_requests` and `administration` write, and the connection grants
   `open_pull_request` and `write_settings`.
3. **Given** an installation on selected repositories, **When** the first sync runs, **Then**
   only those repositories are listed, and a repository granted later appears on the next
   scheduled sync without any Hangar action.
4. **Given** a read-only connection, **Then** its card lists each unavailable capability with
   the grant it would need, and offers no button to widen access.

### User Story 2 — Interrupted, incomplete and repeated flows end in a defined state (Priority: P1)

**Acceptance Scenarios**:

1. **Given** the operator cancels on GitHub (never returns), **Then** nothing is created; a
   later attempt starts cleanly (the stale state is replaced) and reuses an already-created App.
2. **Given** an org member without admin rights *requests* the install, **When** GitHub returns
   with `setup_action=request`, **Then** Hangar creates nothing and the SPA says the install
   awaits an org owner's approval.
3. **Given** the return carries no installation id, **Then** the SPA shows "installation
   incomplete" and nothing is created.
4. **Given** the same org is connected again (reconnect), **Then** the existing connection is
   updated in place — no duplicate, no 500.
5. **Given** the operator changes the repository selection on GitHub, **When** GitHub redirects
   back with `setup_action=update`, **Then** Hangar re-syncs that connection and says so,
   without trusting the redirect to create or change anything.

### User Story 3 — Selection is predictable and connection-scoped (Priority: P1)

**Acceptance Scenarios**:

1. **Given** selection *all* (`null`), **Then** every listed repo is watched, and a newly
   created repo appears on the next sync.
2. **Given** a subset, **Then** exactly those repos are watched; a new repo is not added.
3. **Given** *none* (`[]`), **Then** nothing is watched or polled and the card says "none".
4. **Given** two connections each holding a repo named `api`, **When** one deselects `api`,
   **Then** the other's `api` snapshot, findings and overlays are untouched.
5. **Given** a repo is deselected (or revoked), **Then** its snapshot and remediation overlay
   are removed, single-repo remediation answers 404 for it, and every audit row remains.

### User Story 4 — Expired or revoked credentials are named, never simulated (Priority: P1)

**Acceptance Scenarios**:

1. **Given** the provider answers 401 (or GitHub refuses to mint an installation token), **When**
   a sync runs, **Then** the attempt's reason is `credential_rejected`, the last good snapshots
   remain and are marked degraded, and no demo or simulated data appears.
2. **Given** that state, **Then** the card shows "Credential rejected" with "Reconnect" (App) or
   "Replace credential" (PAT/Gitea).

### User Story 5 — Every advertised path is qualified independently and labeled (Priority: P2)

**Acceptance Scenarios**:

1. **Given** `GET /providers`, **Then** it returns the qualification table (path id, label,
   hermetic evidence, live-verified flag, note) and each card names its path.
2. **Given** a path with no recorded real read-only run, **Then** the add dialog and the card
   label it "Not verified against a live account", and `docs/connecting.md` says the same.
3. **Given** the CI Gitea job, **When** it passes, **Then** the Gitea 1.24 path has observed
   evidence against a real Gitea server (two connections with a same-named repo, none/subset/all,
   a token revoked → `credential_rejected`).

### Edge Cases

- A GHES host and github.com both hosting an org named `acme`: two distinct connection ids.
- The installation is suspended: token mint 403 → `credential_rejected`, not "forbidden repos".
- A partial listing (later page failed) never prunes (spec 006 rule unchanged).
- A demo fixture is never re-synced, reconnected or given a live credential (spec 003).
- `setup_action=update` with an installation id Hangar does not hold → refused, nothing created.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001** The one-click flow MUST cover App creation, installation, return, repo selection
  and first refresh, and `docs/connecting.md` MUST walk through it from an empty instance.
- **FR-002** Every catalog check MUST appear in a permissions-by-signal table naming, per
  check, the GitHub App permission, fine-grained PAT permission, classic PAT scope and Gitea
  token scope it reads with; the table MUST be single-sourced in the provider seam and the
  guide MUST be tested against it.
- **FR-003** The guide MUST list the extra grants each write remediation needs.
- **FR-004** The one-click flow MUST default to read-only; write grants are opt-in.
- **FR-005** The manifest MUST request exactly the read permissions the read signals need, and
  for a writable connection exactly the write permissions the write remediations need.
- **FR-006** Each connection card MUST expose its granted and unavailable capabilities as
  structured fields; the UI shows unavailable ones without prompting for wider access.
- **FR-007** `/installed` MUST handle `setup_action=request` (approval pending) and a missing
  installation id (incomplete) by creating nothing and redirecting with a structured status.
- **FR-008** Reconnecting the same host + owner MUST update the existing connection in place.
- **FR-009** A state-less `setup_action=update` return MAY only schedule a read-only re-sync of
  the connection holding that installation id; anything else is refused.
- **FR-010** Selection `null` = all (including later-eligible repos); FR-011 a non-empty list =
  exactly that subset; FR-012 `[]` = none (nothing watched or polled).
- **FR-013** GitHub App discovery MUST list the installation's granted repositories.
- **FR-014** The App flow MUST NOT copy the GitHub-side selection into Hangar's allowlist.
- **FR-015** A provider 401, or a refused installation-token mint, MUST surface as sync reason
  `credential_rejected` with last good snapshots kept and degraded.
- **FR-016** The card MUST offer the matching recovery (Reconnect / Replace credential).
- **FR-017** Deselection and per-repo revocation MUST remove the repo's snapshot and
  remediation overlay (connection-scoped) so it is no longer a write target.
- **FR-018** No deselection, revocation or removal path may delete audit rows.
- **FR-019** A provider-owned qualification table MUST name each advertised path and its
  evidence; FR-020 the API and UI MUST label paths not verified live; FR-021 no path is
  marked live-verified without a recorded real run.
- **FR-022** A CI job MUST run the Gitea adapter read-only against a real Gitea 1.24 server.
- **FR-023** The guide MUST explain callback reachability and `HANGAR_BASE_URL`.
- **FR-024** Connection ids MUST be unique; a colliding slug gets a deterministic suffix.
- **FR-025** On connection failure Hangar MUST never substitute simulated data (regression test
  at the flow level).

### Key Entities

- **Connection path** — an advertised way to connect (`github-app`, `github-byo-app`,
  `github-pat`, `github-ghes`, `github-ghec-dr`, `gitea-1.24`) with its qualification.
- **Signal permission** — per check: the provider permission each credential type needs.
- **Repo selection** — `all` | `subset` | `none`, derived from the stored allowlist.

## Success Criteria *(mandatory)*

- **SC-001** A one-click connection with defaults requests zero write permissions (test).
- **SC-002** None/subset/all each produce the documented watched set across two syncs,
  including a repo created between them (test, and the CI Gitea run).
- **SC-003** Two connections with a repo of the same name never affect each other under
  selection change, revocation or removal (test, and the CI Gitea run).
- **SC-004** A rejected credential is reported as `credential_rejected` within one sync, with
  no simulated data (test, and the CI Gitea run).
- **SC-005** Every catalog check has a row in the permissions table (test).
- **SC-006** Every advertised path is labeled with its qualification in API, UI and guide.

## Assumptions

- Real GitHub.com / GHES / GHEC-DR / PAT / bring-your-own-App runs need disposable, authorized
  accounts held by the owner; they are an owner-evidence issue, not part of this PR.
- The org-level permission for reading `two_factor_requirement_enabled` is recorded as the
  manifest grants it today (`members: read`) and marked unverified until the owner's run.
- No database migration: `[]` already round-trips through the JSON allowlist column.
