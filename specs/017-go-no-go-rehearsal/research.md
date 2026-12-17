# Research: Go/No-Go Rehearsal

## D1 — The authorized test fleet is a disposable real Gitea server

- **Decision**: Start `gitea/gitea:1.24.6` on the runner, on a private Docker network shared with
  the Hangar container, provision one organization and three repositories, and connect Hangar to it
  through the API with a token scoped to repositories.
- **Rationale**: The demo provider cannot prove the journey: demo connections are never synced
  (`sync.demo_skipped`), and a demo merge is `fixed`/simulated, never `verified` (spec 009). A real
  server reached through Hangar's own adapter proves scoped sync, outage/recovery, a real PR, a
  real merge and a fresh verifying read. The run owns the server, so it is authorized to write.
- **Alternatives**: a hand-written GitHub API stub (a fake; Constitution VIII); the owner's
  fleet (owner-held, and an automated run must never stop or write to it); the demo provider
  (cannot verify).
- **Measured during planning**: Gitea 1.24.6 + local uvicorn: subset sync observed exactly
  `api`, `web` (`docs` listed, not watched); outage → attempt `failed`/`provider_error`,
  `last_sync_at` unchanged, snapshot kept; recovery → `ok`, fresh; preview → remediate opened PR #1
  (`idempotent_hit` on repeat, default branch unchanged); pre-merge reconcile `pr_open`; merge →
  reconcile `verified` at the merge commit; audit `pr_opened`, `pr_open`, `pr_merged`, `verified`,
  all actor `rehearsal-operator`.

## D2 — Reuse, do not duplicate

- Clean install: `run_journey.py` (spec 014) as-is. Backup restore and upgrade (and a second
  protected-access check on a restored instance): `rehearse.py` (spec 007) as-is. Registry reads:
  `promotion.Registry`. The new code is only what had no packaged rehearsal: the operator journey
  against a real provider and the decision tooling.

## D3 — Recommendation vocabulary

- `no-go` / `hold` / `ready-for-owner-decision`. No `go`: publication is an owner act recorded in
  the decision record. A pull-request build (no registry digest) is at most `hold`.

## D4 — Separate approvals as data, validated

- TOML decision record (same format family as the ledger, stdlib `tomllib`). `check-decision`
  encodes the ordering promote → verify-public → announce and the coverage precondition.

## D5 — Unsupported promises are claim-marked

- Promises are tied to ledger claim ids with `<!-- claim: ID -->` markers; the check is mechanical
  and the removal is a human edit. The README is owned by spec 11's rewrite and gets no markers
  here; the runbook says to run `promises` over any surface that is marked.

## D6 — Public verification compares bytes by git blob id

- The rehearsed guide is identified by its git blob id at the frozen revision; the published file
  fetched from `raw.githubusercontent.com/get2knowio/hangar/v<version>/…` is hashed the same way
  (`sha1("blob <len>\0" + bytes)`), so "the public quickstart is the rehearsed one" is exact.

## D7 — CI shape

- New workflow, not a required check; per-platform legs from `deploy/platforms.json`; a final
  `record` job (`if: always()`) aggregates the downloaded reports. `workflow_dispatch` input
  `image` rehearses a pushed reference (pulled anonymously) — the final-digest run the owner
  triggers. No `packages: write`, no `id-token`, no secrets.

## D8 — Gitea outage simulation

- `docker stop` / `docker start` of the run's own Gitea container. Hangar's
  `HANGAR_STALE_AFTER_SECONDS` (documented, `docs/configuration.md`) is set low for the rehearsal
  container so the kept snapshot is flagged stale within the outage; `HANGAR_POLL_INTERVAL_SECONDS`
  is set high so only the rehearsal's own syncs run (deterministic). Neither is a security knob.
