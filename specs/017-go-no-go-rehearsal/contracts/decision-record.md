# Contract: the decision record

A TOML document filled by the owner from `docs/release/decision-record.template.toml`, kept with
the release (it may be committed under `docs/release/decisions/` or attached privately; the
public links it lists are public by definition). Validated by `go_no_go.py check-decision`. A record with any problem approves nothing.

## Fields

| Field | Type | Required | Notes |
|---|---|---|---|
| `schema_version` | int | yes | `1` |
| `id` | string | yes | `GNG-YYYY-MM-DD[-n]` |
| `owner` | string | yes | non-empty, the decision owner |
| `candidate.version` | string | yes | `X.Y.Z` or `X.Y.Z-rc.N` |
| `candidate.digest` | string | yes | `sha256:<64 hex>` or `""` until frozen |
| `candidate.revision` | string | yes | 40 hex or `""` until frozen |
| `candidate.frozen_inputs` | string | yes | pointer to `frozen-inputs.json` (run URL) or `""` |
| `recommendation.value` | string | yes | `no-go` \| `hold` \| `ready-for-owner-decision` \| `pending` |
| `recommendation.record` | string | yes | pointer to the go/no-go record or `""` |
| `scope.included`, `scope.excluded` | arrays of strings | yes | non-empty `included` |
| `[[risk]]` | tables | yes (≥0) | `risk`, `owner`, `mitigation`, `accepted_by` (`""` = not accepted) |
| `public_links` | table of strings | yes | `release`, `image`, `quickstart`, `announcement`, `security_policy` (`""` until known) |
| `rollback_drill` | table | yes | `date`, `from_digest`, `to_digest`, `result` (`pass`\|`fail`\|`pending`), `evidence` |
| `[[tester]]` | tables | yes (≥0) | `who` (a handle or "tester A"), `path`, `date`, `feedback` (pointer), `blocking` (bool) |
| `[[coverage]]` | tables | yes | one per area × window: `area` ∈ {`install-failures`, `provider-errors`, `incorrect-writes`, `security-reports`}, `window` ∈ {`first-day`, `first-week`}, `assignee`, `channel`, `response` |
| `post_promotion` | table | yes | `result` (`verified`\|`mismatch`\|`pending`), `digest`, `evidence`, `date` |
| `unsupported_promises` | int | yes | count from `promises` at decision time (`-1` = not yet run) |
| `approvals.promote`, `approvals.announce` | tables | yes | `approved` (bool), `approver`, `date`, `digest`, `statement` |

## Rules (`check-decision`)

| Code | Rule |
|---|---|
| D001 | Parses; `schema_version == 1`; required tables and fields exist with the right types |
| D002 | Enum outside its set (recommendation, rollback result, coverage area/window, post-promotion result) |
| D003 | `owner` empty, or `scope.included` empty |
| D004 | A digest is not `sha256:` + 64 lowercase hex (where non-empty), a revision not 40 lowercase hex |
| D005 | An approval marked `approved` lacks `approver`, `date`, `digest` or `statement` |
| D006 | A promote approval whose digest differs from `candidate.digest` |
| D007 | A promote approval while `recommendation.value` is `no-go` or `pending` |
| D008 | A promote approval without a `pass` rollback drill |
| D009 | An announce approval without an approved promote approval for the same digest |
| D010 | An announce approval without `post_promotion.result == "verified"` for that digest |
| D011 | An announce approval while any of the eight area × window pairs has no assignee |
| D012 | An announce approval while `unsupported_promises != 0` |
| D013 | An approval while a `[[tester]]` entry is `blocking` |
| D014 | An approval while a `[[risk]]` has empty `accepted_by` |
| D015 | A string matches a secret pattern (same patterns as the ledger's L016) |
| D016 | An approval while no `[[tester]]` entry is recorded |
| D017 | An announce approval while any `public_links` value is empty |

The template as shipped passes every rule and reports both approvals `not approved`.
