# Implementation Plan: First Fleet Connection

**Branch**: `013-first-fleet-connection` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

## Summary

Make the first connection least-privilege by default, honest under every interruption, and
qualified per advertised path. Fix the nine grounded defects (spec §Clarifications D1–D9) in
the provider seam and the connection services/routes, expose selection mode, capabilities and
path qualification as structured contract fields, render them on the Providers screen, write
`docs/connecting.md` (walkthrough, callback reachability, permissions by signal, write grants,
lifecycle, qualification, owner procedure), and add a CI job that runs the Gitea adapter
read-only against a real Gitea 1.24 container.

## Technical Context

Python 3.13 / FastAPI / async SQLAlchemy / githubkit / httpx (respx in tests); React 18 + TS +
TanStack Query, vitest. SQLite. No new dependency, no migration (`[]` round-trips through the
existing JSON allowlist column). Tests hermetic (TestClient, respx, scripted providers); the
Gitea CI job is the only non-hermetic proof and runs only in CI (Docker service container).

## Grounding — current code at `main` 1e1858d

Prompt anchors (which pointed at `5ebdb64`) re-verified on 1e1858d:

| Area | File (1e1858d) | Fact |
|---|---|---|
| One-click flow | `backend/src/hangar/providers/github/app_flow.py` | `/new` (writable default True), `/created`, `/installed` (installation_id required, state required), `_resolve_installation` copies the selection into the allowlist; remove uninstalls + retains audit |
| Manifest permissions | same, `_manifest_permissions` | read: metadata, administration, security_events, vulnerability_alerts, members; write adds contents, pull_requests only |
| Discovery | `providers/github/adapter.py` `discover_repos` / `_send` | `/orgs/{o}/repos` then `/users/{o}/repos`; 404→`_NOT_FOUND`, 403→`_FORBIDDEN` for every request including githubkit's token mint |
| Gitea client | `providers/gitea/client.py` `GiteaClient.get` | 401 and 403 → `_FORBIDDEN` |
| Connections | `services/connections.py` | `_slugify(label)` id; `[]`→`None`; capabilities granted read ∪ (write if writable) |
| Routes | `api/providers.py` | card, add, credential replace, repos GET/PUT, sync, delete, audit |
| Sync | `services/sync.py` `_sync_locked` | allowlist filter + `prune_repos_outside_allowlist` (snapshots only); authoritative prune also drops overlays |
| Read signals | `providers/github/detection.py` `OBSERVATIONS`, endpoint reads | contents/trees/blobs/commits/releases (contents), protection/actions perms/vuln alerts/auto fixes (administration), code-scanning (security_events), actions/runs (actions), pulls (pull_requests), dependabot/alerts (vulnerability_alerts), `/orgs/{o}` (org) |
| SPA | `frontend/src/screens/Providers.tsx`, `components/ConnectionModals.tsx` | `?connected` / `?connect_error` handling; link hard-codes `writable=true`; picker sends `[]` for none |
| Contract | `specs/001-fleet-control-plane/contracts/openapi.yaml` | `ConnectionCard`, `SyncReason`, `/providers/*` |

## Constitution Check

- **I Provider-agnostic** — all permission names, host math, qualification paths live in
  `providers/`; services/domain get neutral fields (`selection`, capability ids,
  `credential_rejected`, `connection_path`). PASS.
- **II PR-first** — no write path changes; write grants only documented and requested on opt-in. PASS.
- **III Fail closed** — read-only default; CSRF state still required to create/mutate; state-less
  update only schedules a read-only sync for an installation we already hold. PASS.
- **VI Resilience** — credential rejection keeps last good snapshots; partial listings never prune. PASS.
- **VII Typed contracts** — OpenAPI updated, `npm run gen:api`; structured fields, no string parsing. PASS.
- **VIII Honest state** — no live-verified claim without a run; no simulated data on failure. PASS.

## Project Structure

```
backend/src/hangar/
  providers/base.py                 + ProviderCredentialRejected
  providers/github/permissions.py   NEW signal→permission table, manifest permissions, write grants
  providers/github/adapter.py       installation discovery, credential rejection mapping
  providers/github/app_flow.py      read-only default, request/incomplete/reconnect/update
  providers/gitea/client.py         401 → ProviderCredentialRejected
  providers/qualification.py        NEW connection paths + path_for(connection)
  domain/models.py                  SyncReason.credential_rejected
  services/connections.py           unique ids, [] = none, reconnect helper, capability view
  services/sync.py                  record credential_rejected
  persistence/repositories.py       deselection prune drops overlays
  api/providers.py                  card fields, qualification, selection semantics
frontend/src/screens/Providers.tsx, components/ConnectionModals.tsx, lib/freshness.ts
docs/connecting.md                  NEW
.github/workflows/gitea-live.yml    NEW (real Gitea 1.24 container)
scripts/qualify/gitea_live.py       NEW (driver for the CI job)
```

## Phases

1. Seam: exceptions, permissions table, qualification table, discovery, credential mapping.
2. Services/routes: ids, selection, reconnect, install callback states, card fields.
3. Contract + SPA.
4. Docs, ledger, changelog, CI Gitea job, owner-evidence issue.

## Risks

- GitHub permission names for the org 2FA read are not verifiable hermetically → marked unverified.
- `/installation/repositories` pagination shape differs from list endpoints (object with
  `repositories`) → projected in `_listing_fields`; covered by a test.
- Gitea 401 semantics for scoped tokens → proven by the CI job against a real server.

## Analysis (speckit-analyze, auto-remediated)

| Finding | Severity | Remediation |
|---|---|---|
| FR-025 (no simulated data) had no explicit task | Medium | Covered in T015 (credential-rejected flow asserts no demo/simulated rows) |
| FR-002 requires the doc be tested against the code table | Medium | T014 parses `docs/connecting.md` rows |
| FR-022 evidence could be over-claimed | High | Ledger records the Gitea CI job only if observed passing; `live_verified` stays false |
| Behavior change `[]` = none breaks an existing test's assertion | Medium | Called out in contract delta, CHANGELOG and PR as a breaking API change; test rewritten to the new contract, not deleted |
| Coverage: every FR maps to ≥1 task; no orphan tasks | — | none |
