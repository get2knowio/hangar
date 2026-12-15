# Research: Explainable Scores

The anchors were verified against `main` at `0f173cd` on 2026-12-15 by reading the code directly. This run had no subagent tool, so there was no Explore subagent.

## Verified anchors

| Claim from the brief | Verified at | Result |
|---|---|---|
| `effective_status` falls through to pass | `backend/src/hangar/domain/policy.py:55-78` (final `return FindingStatus.passing`) | True |
| Snapshots record only fails and unknowns | `domain/models.py` `Repo.fails/.unknowns`; `persistence/models.py:92-93` | True |
| README says 31 checks; CATALOG has 32 | `README.md:54,77,191`; `len(CATALOG) == 32` (10/7/4/6/5) | True |
| `app_flow.py:75` docstring says 31 | `providers/github/app_flow.py:75` | True |
| `test_catalog_has_exactly_31_checks` asserts 32 | `backend/tests/unit/test_check_eval.py` | True (name drift only) |
| `unknown` counts against compliance | `policy.hygiene` counts only `passing` in the numerator over `scored_checks` | True |
| All-suppressed → 100; empty fleet → 0 | `policy.hygiene` `if not checks: return 100`; `scorecard.py`/`overview.py` `... if repos else 0` | True |
| Unknown evidence always "Insufficient scope…" | `policy.evidence_for` | True, including the Gitea `_GITHUB_ONLY_UNKNOWN` platform gaps |
| "Mark merged" → `fixed` → pass | `policy.effective_status` maps `RemediationState.fixed` → `passing` | True (spec 06 owns the fix) |
| `dep_review` = workflow presence only | `providers/github/detection.py` `_workflows_group` | True (#110) |

The baseline is backend 389 passed and frontend 44 passed.

## Decisions

### R1: Snapshot records `evaluated` and `unknown_reasons` (#204)

- **Decision**: Add `Repo.evaluated: list[str] | None` and `Repo.unknown_reasons: dict[str, UnknownReason]`. Detection groups add their covered IDs to `evaluated` when they run, so the set reflects that interrogation, not a static claim.
- **Rationale**: The issue requires the adapters to report what they actually evaluated. Per-interrogation membership keeps a future detector change honest, and a test ties it to the declared observation table.
- **Alternatives**: A positive `passes` list (equivalent, but it needs every implicit-pass site rewritten); a static per-adapter set (cannot express per-interrogation gaps); keeping fall-through to pass with a catalog allowlist (still fabricates).

### R2: Unknown reason taxonomy

- **Decision**: `missing_permission` | `unavailable` | `undeterminable` | `not_evaluated`. An unknown with no recorded reason (legacy rows) reads as `undeterminable`.
- **Mapping (GitHub)**: capability not granted or 403 → `missing_permission`; `security_and_analysis` absent → `missing_permission`; `/orgs/{owner}` 404 (the owner is a user, not an org) → `unavailable`; truncated tree, an unexpected body, or no CI runs → `undeterminable`.
- **Mapping (Gitea)**: `_GITHUB_ONLY_UNKNOWN` → `unavailable`; `_UNIMPLEMENTED_UNKNOWN` → `not_evaluated` (and excluded from `evaluated`); capability or 403 → `missing_permission`; no CI → `undeterminable`.

### R3: Legacy rows

- **Decision**: An `evaluated` that is `NULL` means nothing was evaluated, so non-fail, non-unknown checks become `not_evaluated` with the evidence "Awaiting re-evaluation on the next sync". There is no backfill.
- **Rationale**: Any backfill would recreate the fabricated pass. The poller rewrites a live snapshot within one poll interval. Demo rows written before the upgrade stay `not_evaluated`; demo data is opt-in, and reseeding a fresh DB writes `evaluated`.

### R4: Determinations versus status

- **Decision**: Keep `FindingStatus` (glyphs, cells and existing clients are unchanged). Add `Determination` = `verified_pass | remediated | pending | working | fail | unknown | suppressed`. Status is derived from determination (`verified_pass`/`remediated` → `pass`).
- **Rationale**: This represents "pending vs verified pass" distinctly (the brief's requirement for spec 06) without changing how `fixed` counts, which is spec 06's decision.

### R5: Score breakdown and the not-measured rule

- **Decision**: numerator = `verified_pass + remediated`; denominator = enabled − suppressed; coverage = (denominator − unknown) / denominator, rounded. `measured` is true iff denominator > 0 and at least one scored check is determined. Unmeasured reasons are `no_enabled_checks`, `all_suppressed` and `nothing_determined`. Fleet compliance is the mean of measured repos' rounded scores, `null` with `no_repos` / `no_measured_repos` otherwise. "Clear" counts measured repos at or above 85.
- **Rounding**: Python `round` (half to even), unchanged. The fixture avoids .5 boundaries so the hand calculation is unambiguous.

### R6: Staleness

- **Decision**: `stale = last_evaluated_at is None or now − last_evaluated_at > stale_after_seconds`, reusing `services.sync.is_stale`. It is reported on the breakdown and on Repo Detail. It never changes the score.

### R7: Observation inventory location

- **Decision**: `CheckObservation(observation, capability, fallback, evaluated)` lives in `providers/base.py` (a neutral shape). Each adapter's `detection.py` exports `OBSERVATIONS: dict[str, CheckObservation]`. `providers/inventory.py` maps a provider type to its table and computes the best available action per provider (`Check.tier_for(adapter.declared_capabilities())`).
- **Generator**: `scripts/check_inventory.py render --write|check` imports `hangar` (run with the backend venv) and writes `docs/checks.md`. `backend/tests/unit/test_check_inventory.py` asserts that the rendered output equals the committed file.
- **Alternatives**: A `RepoProvider` protocol method (touches every fake provider and `registry.py`, which spec 003 owns); a hand-written doc (drifts).

### R8: README checks

- **Decision**: A test finds every `\b(\d+)-check\b` / `\b(\d+) checks\b` mention in the README and `app_flow.py` and asserts each equals `len(CATALOG)`. It also asserts one bold table row per catalog label and that the table row count equals `len(CATALOG)`. The existing doc_url mirror test stays. Edit only README lines 54, 77, 101 (relabel) and 191.

### R9: #110, the dependency graph

- **Decision**: Document the blind spot and keep #110 open. Relabel `dep_review` to "Dependency review workflow present". Add `evidence_pass` stating that the dependency graph is not verified. List the graph in `docs/checks.md` (blind spots section) and `docs/scoring.md`.
- **Rationale**: The issue itself shows that `vulnerability-alerts` is not a proxy, and that the SBOM endpoint can return 404 on a freshly enabled repo. Without a real credential, no reliable mapping of the disabled-graph response can be verified. A guessed mapping would fabricate a fail or a pass, which violates Principle VIII. Real-provider evidence is the follow-up on #110.

### R10: Shared fixture and golden

- **Decision**: `backend/tests/fixtures/explainable_scores.json` holds connections, snapshots, remediations and the hand-calculated `expected` block. The integration test seeds a DB with no demo data, calls the four endpoints, asserts against `expected`, runs a sync cycle with a fixture provider (monkeypatched into `services.sync.provider_for`) that re-interrogates to the same snapshots, and asserts again. The score-relevant subset of the payloads is compared to `explainable_scores.api.json`, which is regenerated by running the test module as a script (`python tests/integration/test_explainable_scores.py --write-golden`). The frontend test reads the golden file with `node:fs` and renders the screens with mocked hooks.

### R11: Migration

- **Decision**: Revision `c05e7a1b9d42`, down_revision `f5a6b7c8d9e0`, adding nullable JSON columns `repos.evaluated` and `repos.unknown_reasons`. Downgrade drops them in batch mode.

## Hand calculation for the fixture (32 enabled checks)

| Repo (connection) | Suppressed | Denominator | Verified | Remediated | Pending | Fail | Unknown | Numerator | Score | Coverage |
|---|---|---|---|---|---|---|---|---|---|---|
| `api` (gh-acme) | 2 | 30 | 25 | 1 | 1 | 2 | 1 | 26 | 26/30 = 86.67 → **87** | 29/30 = 96.67 → **97** |
| `api` (gh-labs) | 0 | 32 | 26 | 0 | 0 | 3 | 3 | 26 | 26/32 = 81.25 → **81** | 29/32 = 90.63 → **91** |
| `infra` (gitea-home) | 0 | 32 | 19 | 0 | 0 | 4 | 9 | 19 | 19/32 = 59.38 → **59** | 23/32 = 71.88 → **72** |
| `sandbox` (gitea-home) | 32 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | **not measured** (all_suppressed) | n/a |
| `locked` (gh-labs) | 0 | 32 | 0 | 0 | 0 | 0 | 32 | 0 | **not measured** (nothing_determined) | 0 |

Fleet: measured = 3 of 5, mean (87 + 81 + 59) / 3 = 75.67 → **76**; clear (≥ 85) = **1**.
