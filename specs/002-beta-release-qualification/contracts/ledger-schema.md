# Contract: `docs/release/ledger.toml` schema and check rules

The ledger is a TOML document read with Python's `tomllib`. It is the single source of truth. `docs/release/LEDGER.md` is generated from it and must never be hand-edited.

## Top level

```toml
schema_version = 1
updated = 2026-12-15            # TOML local date, the last date the ledger was materially changed

[candidate]                     # exactly one current release candidate (FR-003)
id = "cand-2026-12-15"
...

[[candidate_history]]           # zero or more earlier candidates, newest first (FR-003)
...

[[claim]]                       # one per claim (FR-004, FR-005, FR-013)
...

[[matrix]]                      # support-matrix rows (FR-009..FR-012)
...

[[decision]]                    # scope decisions, newest first; decision[0] is current (FR-019, FR-020)
...

[[pending]]                     # pending changes reconciled, never assumed merged (FR-021)
...
```

## `[candidate]` and `[[candidate_history]]`

| Field | Type | Required | Meaning |
|---|---|---|---|
| `id` | string | yes | Unique, `cand-YYYY-MM-DD[-n]` |
| `observed` | date | yes | When the comparison was run |
| `release_tag` | string | yes | Latest published release tag, e.g. `v0.3.11` |
| `release_commit` | string | yes | Full 40-hex SHA the release tag points at |
| `main_commit` | string | yes | Full 40-hex SHA of the selected default-branch revision |
| `commits_ahead` | integer ≥ 0 | yes | Commits on main not in the release |
| `candidate_revision` | string | yes | Full 40-hex SHA being qualified |
| `candidate_digest` | string | no | `sha256:<64 hex>` image index digest once promoted; empty until then |
| `notes` | string | no | Free text |
| `[[candidate.tags]]` | array | yes, ≥1 | One per registry tag compared |

Each `tags` item:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `tag` | string | yes | e.g. `latest`, `0`, `0.3`, `0.3.11` |
| `digest` | string | yes | `sha256:<64 hex>` index digest, or `"unresolved"` if the registry could not be read |
| `platforms` | array of strings | yes | e.g. `["linux/amd64", "linux/arm64"]` (attestation manifests excluded) |
| `matches_release` | bool | yes | Whether `digest` equals the release version tag's digest |
| `platform_digests` | table | yes when `digest` is resolved | `{ "linux/amd64" = "sha256:…", "linux/arm64" = "sha256:…" }`, per-platform manifest digests (US1 AS-1) |

## `[[claim]]`

| Field | Type | Required | Allowed values / format |
|---|---|---|---|
| `id` | string | yes | Unique. `^[A-Z]+(-[A-Z0-9]+)+$`, e.g. `SC-001`, `README-QUICKSTART`, `REL-TAGS` |
| `title` | string | yes | One line |
| `claim` | string | yes | The promise, quoted or faithfully paraphrased |
| `source` | string | yes | e.g. `spec 001 SC-003`, `README § Providers`, `release integrity` |
| `sc` | array of strings | no | Spec-001 criteria this claim traces, e.g. `["SC-007"]` |
| `journey` | string | yes | User journey in one or two sentences |
| `owner` | string | yes | Non-empty, e.g. `@pofallon` |
| `role` | string | yes | `release` \| `operator` \| `product` \| `security` \| `launch` |
| `implementation` | array of strings | yes | Repo paths (optionally `path:line`). May be empty only when `status = "contradicted"` and nothing implements the claim |
| `tests` | array of tables | yes | Existing tests. Empty array means "none exist" and requires `missing_proof` |
| `missing_proof` | string | yes | What evidence would make it verified. `""` only allowed when `status = "verified"` |
| `status` | string | yes | `verified` \| `unverified` \| `failed` \| `contradicted` |
| `revision` | string | cond. | Required when status is `verified` or `failed`. The 40-hex SHA under test |
| `digest` | string | cond. | Required when `verified` and any evidence item is `packaged` or `real-provider` |
| `follow_up` | array of strings | cond. | Required, non-empty, unless `status = "verified"`. Each item is `#<n>` (issue/PR) or `spec <NN>` (a later Before-We-Announce prompt 02–13) |
| `beta_gating` | bool | no | Default `false`. `true` when the current decision lists it |
| `[[claim.evidence]]` | array of tables | cond. | ≥1 required when `verified`, `failed` or `contradicted` |

Each `tests` item: `{ path = "backend/tests/...py", names = ["test_x"], class = "mocked" | "packaged" | "real-provider" }`.

Each `evidence` item:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `date` | date | yes | When observed |
| `class` | string | yes | `mocked` \| `packaged` \| `real-provider` \| `inspection` (`inspection` = reading code, docs or public artifacts without running the product) |
| `environment` | string | yes | Where it ran (sanitized) |
| `steps` | string | yes | Repeatable steps or the command |
| `expected` | string | yes | |
| `observed` | string | yes | Non-empty |
| `revision` | string | yes | 40-hex SHA it ran against |
| `digest` | string | cond. | Required when `class` is `packaged` or `real-provider` |
| `artifact` | string | no | Sanitized pointer, e.g. a CI run URL or "private: maintainer vault" |

## `[[matrix]]`

| Field | Type | Required | Allowed values |
|---|---|---|---|
| `path` | string | yes | `github-app` \| `github-pat` \| `ghes` \| `ghec-dr` \| `gitea` |
| `provider_version` | string | yes | e.g. `hosted (2026-12-15)`, `GHES 3.16`, `Gitea 1.24`, or `untested` |
| `permission` | string | yes | `read-only` \| `write` |
| `access_mode` | string | yes | `disabled-loopback` \| `forward-auth` \| `oidc` |
| `database` | string | yes | `sqlite` \| `postgres` |
| `arch` | string | yes | `amd64` \| `arm64` |
| `classification` | string | yes | `supported` \| `experimental` \| `deferred` |
| `claims` | array of strings | yes, ≥1 | Claim ids that evidence this row (must exist) |
| `loses` | string | cond. | Required, non-empty, unless `classification = "supported"` (FR-012) |
| `notes` | string | no | |

## `[[decision]]`

| Field | Type | Required | Meaning |
|---|---|---|---|
| `id` | string | yes | `DEC-YYYY-MM-DD[-n]`, unique |
| `date` | date | yes | |
| `owner` | string | yes | Decision owner |
| `status` | string | yes | `adopted` \| `superseded` |
| `ledger_revision` | string | yes | Candidate id the decision was made against |
| `basis` | string | yes | Where the decision came from |
| `ratification` | string | yes | How it became binding (e.g. "merge of the PR introducing it") |
| `included` | array of strings | yes, ≥1 | Included capabilities, plain language |
| `excluded` | array of tables | yes | `{ capability = "...", classification = "experimental" \| "deferred", loses = "..." }` |
| `gating` | array of strings | yes, ≥1 | Claim ids that must all be `verified` before announcement (must exist) |
| `rule` | string | yes | Must state that announcement is blocked while any gating claim is not verified |

Exactly one decision may have `status = "adopted"`, and it must be the first.

## `[[pending]]`

| Field | Type | Required |
|---|---|---|
| `ref` | string | yes (`#<n>` or a short label, e.g. `dependabot-backlog`) |
| `title` | string | yes |
| `state` | string | yes (`open` \| `merged` \| `closed`, as observed) |
| `observed` | date | yes |
| `affects` | array of strings | yes (claim ids, must exist) |
| `requalify` | string | yes (the rule if it merges) |

## Check rules (`scripts/release_ledger.py check`)

Each rule has a stable code. A failure prints `<CODE> <claim-or-object-id>: <message>`, and `check` exits 1 if any rule fails.

| Code | Rule |
|---|---|
| `L001` | Document parses, `schema_version == 1`, and required top-level tables exist (`candidate`, ≥1 `claim`, ≥1 `matrix`, ≥1 `decision`) |
| `L002` | A required field is missing or has the wrong type (on any object) |
| `L003` | An enum value is outside its allowed set (status, class, role, path, permission, access_mode, database, arch, classification, decision status, pending state) |
| `L004` | Duplicate id (claim, decision, candidate across current + history) |
| `L005` | Claim `owner` is empty |
| `L006` | A `verified` claim lacks: ≥1 evidence item, a non-empty observed result on each evidence item, or `revision` |
| `L007` | A `verified` claim with any `packaged`/`real-provider` evidence lacks a `sha256:` digest on the claim and on those evidence items |
| `L008` | A claim that is not `verified` has an empty `follow_up`, or a `follow_up` item is not `#<n>` or `spec <02-13>` |
| `L009` | One of SC-001 … SC-010 is not traced by any claim (via `id` or `sc`) |
| `L010` | A matrix row, decision gating item or pending `affects` references an unknown claim id |
| `L011` | A `supported` matrix row has no referenced claim that is `verified` with `packaged` or `real-provider` evidence |
| `L012` | A matrix row that is not `supported`, or an `excluded` decision item, lacks `loses` |
| `L013` | Decision invariants: exactly one `adopted`, it is first, its `rule` mentions that announcement is blocked, and its `ledger_revision` names the current or a historical candidate |
| `L014` | A claim with an empty `tests` array has an empty `missing_proof`, or a non-verified claim has an empty `missing_proof` |
| `L015` | A SHA field is not 40 lowercase hex, or a digest (including every `platform_digests` value) is not `sha256:` + 64 lowercase hex (`"unresolved"` allowed only on candidate tag `digest`, with `platform_digests` then empty) |
| `L016` | A string field matches a secret pattern (`gh[pousr]_[A-Za-z0-9]{20,}`, `github_pat_`, `-----BEGIN`, a Fernet-key-shaped 44-char urlsafe-base64 string ending `=`) (FR-018) |
| `L017` | The committed `LEDGER.md` differs from `render` output (checked by `check --view docs/release/LEDGER.md` and by the test) |
| `L018` | Candidate invariants: `candidate_revision` equals `main_commit` or `release_commit`; each tag's `matches_release` agrees with digest equality against the release version tag's digest |
