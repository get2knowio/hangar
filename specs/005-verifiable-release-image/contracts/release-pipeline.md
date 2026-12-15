# Contract: release pipeline (`.github/workflows/release.yml`)

Pinned by `backend/tests/unit/test_release_workflow.py`.

## Triggers
- `push: tags: ["v*"]` — the only publishing event. No `branches`, no `release`, no `pull_request`.
- `workflow_dispatch` with input `inject_gate_failure` (boolean, default false) — rehearsal: runs every gate and `decide`, publishes nothing.

## Top level
- `permissions: {}` (every job declares its own).
- No workflow-level `concurrency` keyed on `github.ref`.

## Jobs (needs → job)
| Job | needs | Permissions | Notes |
|---|---|---|---|
| `prepare` | — | contents: read | classify tag, main reachability, version consistency, read `deploy/platforms.json` |
| `checks` | prepare | contents: read | `uses: ./.github/workflows/ci.yml` |
| `build` | prepare | contents: read, packages: write | one multi-platform build, candidate tag, `sbom: true`, `provenance: mode=max`, outputs `digest`, `platform_digests`; refuses an index whose platforms differ from `deploy/platforms.json` (`promotion.py index --expect-platforms`) |
| `scan` | prepare, build | contents: read | matrix over platforms (native runner), grype, report artifact |
| `smoke` | prepare, build | contents: read | matrix over platforms (native runner), anonymous pull, `smoke_image.sh`; injected failure step (rehearsal only) |
| `decide` | prepare, checks, build, scan, smoke | contents: read | `promotion.py plan`; fails on `conflict` |
| `sign` | prepare, build, decide | contents: read, packages: write, id-token: write, attestations: write | `if: github.event_name == 'push'`; cosign keyless + provenance attestation |
| `verify-signature` | prepare, build, sign | contents: read | matrix over platforms, `cosign verify` with exact identity, anonymous |
| `publish` | prepare, build, scan, decide, verify-signature | contents: write, packages: write | `if: github.event_name == 'push'`; `concurrency: {group: ghcr-promotion, cancel-in-progress: false}`; version tag, aliases, verify, record, GitHub Release |
| `verify-published` | prepare, build, publish | contents: read | matrix: anonymous pull by version tag, digest equality, cosign verify |

## Invariants
1. `publish` transitively needs every gate (`checks`, `build`, `scan`, `smoke`, `decide`, `sign`, `verify-signature`).
2. No job or step upstream of `publish` sets `continue-on-error`, and no job-level `if:` upstream of `publish` contains `always()`, `failure()` or `cancelled()`. The only step-level exception is `if: ${{ !cancelled() }}` on an `actions/upload-artifact` step, which keeps a failing gate's report without changing the job's result.
3. Only `build`, `sign` and `publish` hold `packages: write`; only `sign` holds `id-token: write`/`attestations: write`; only `publish` holds `contents: write`.
4. Every external `uses:` is pinned to a 40-hex commit SHA (all workflows).
5. No workflow file names a platform literal (`linux/amd64`, `linux/arm64`); platforms come from `deploy/platforms.json`.
