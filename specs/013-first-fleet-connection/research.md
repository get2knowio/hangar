# Research: First Fleet Connection

## R1 — Read-only manifest permissions (D1, D2)
Decision: derive the manifest from one provider-owned table (`providers/github/permissions.py`)
mapping each read signal to its GitHub App permission. Read set: `metadata`, `contents`,
`administration`, `actions`, `pull_requests`, `security_events`, `vulnerability_alerts`
(Dependabot alerts), `members` (org). Rationale: every endpoint detection reads maps to one of
these per GitHub's REST permission docs; the table is tested to cover all 32 checks.
Alternative rejected: keep the narrower set — leaves file/workflow checks `unknown` on private repos.

## R2 — Write grants (D3)
`open_pull_request` → `contents: write` + `pull_requests: write` (+ `workflows: write` only if a
remediation writes under `.github/workflows/`, which none do today); `write_settings` (enable
Dependabot alerts / security updates) → `administration: write`. PAT: classic `repo`;
fine-grained Contents/Pull requests/Administration read-write. Gitea: `write:repository`.

## R3 — Installation discovery (D5)
For an App connection list `GET /installation/repositories` (authoritative for what the
installation grants, paginated, `{total_count, repositories}`); the token/PAT path keeps
`/orgs` → `/users`. Rationale: a public org repo not granted to the App is visible via
`/orgs/{o}/repos` and would be listed but unreadable.

## R4 — Credential rejection (D8)
GitHub: any 401 ("Bad credentials"), and a failed `POST /app/installations/{id}/access_tokens`
(401/403/404 — uninstalled, suspended, key revoked) → `ProviderCredentialRejected`. Gitea: 401.
403 keeps meaning "this resource is not readable" (unknown), never rejection.

## R5 — Selection semantics (D4)
`null` all / list subset / `[]` none. No migration: no stored `[]` exists today (it was
normalized away), so existing rows keep their meaning.

## R6 — Connection ids (D6)
Keep the slug for readability; append `-2`, `-3`, … on collision. Deterministic, no migration.

## R7 — Callback states (D7)
`setup_action=request` → `/providers?connect_status=approval_pending`; no installation id →
`connect_error=installation_incomplete`; reconnect → update in place
(`connect_status=reconnected`); state-less `update` with a held installation id → background
sync + `connect_status=selection_updated`.

## R8 — Qualification
Paths: `github-app` (one-click, github.com), `github-byo-app`, `github-pat`, `github-ghes`,
`github-ghec-dr`, `gitea-1.24`. Each: hermetic test files, `live_verified=false`, note. The CI
Gitea job is "real provider in CI", recorded in the ledger only once observed passing — it does
not flip `live_verified` (that remains the owner's run on their own instance).
