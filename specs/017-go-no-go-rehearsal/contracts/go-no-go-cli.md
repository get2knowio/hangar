# Contract: `scripts/release/go_no_go.py`

Standard library only. Exit codes: 0 success, 1 check failed / not verified, 2 invalid input,
3 registry or network error. No subcommand writes to a registry, creates a tag or release, or
posts anywhere.

## `freeze --image REF --platform P [--revision SHA] [--out FILE]`

Writes `frozen-inputs.json`:

```json
{
  "image": "hangar:rehearsal",
  "digest": null,
  "image_id": "sha256:…",
  "release_digest": false,
  "revision": "<40 hex>",
  "objects": {"docs": "<tree id>", "docs/quickstart.md": "<blob id>", "deploy/quickstart/compose.yaml": "…",
              "deploy/quickstart/demo.compose.yaml": "…", "docs/release/announcement-draft.md": "…",
              "docs/release/ledger.toml": "…"},
  "platform": "linux/amd64",
  "frozen_at": "…"
}
```

`digest` is the registry digest when `REF` is `name@sha256:…` (then `release_digest: true`);
otherwise `null`, with the local `image_id` from `docker image inspect` (`release_digest: false`).
`--revision` defaults to `git rev-parse HEAD`. A missing object is an input error (exit 2).

## `record --reports DIR [--platforms-file PATH] [--ledger PATH] [--surface PATH …] [--out DIR]`

Reads, for each platform leg directory under `DIR`, its `frozen-inputs.json` and the
`journey-report.json`, `operator-rehearsal.json` and `rehearsal-report.json` files found beneath it.
There is one recovery component per starting release in `deploy/upgrade-starts.json`,
`recovery@<release>` (today `recovery@v0.3.11`, `recovery@v0.4.0` and `recovery@v0.5.0`), read from the
`rehearsal-report.json` whose `from` names it; a recovery report from an unlisted start, or a
second one from the same start, is `no-go`.
`--surface` defaults to `docs/release/announcement-draft.md`. Writes `go-no-go-record.json` and `.md` (and appends the Markdown to
`$GITHUB_STEP_SUMMARY` when set). Exit 1 when the recommendation is `no-go`, else 0.

Required per platform leg: the component reports (journey, operator, and recovery from every start), each `result: pass`, each naming the
frozen image, and (when the report carries one) the frozen revision. Required steps: the journey's
`fetch … verify`, the operator rehearsal's eight steps, the recovery rehearsal's `restore-clean-instance`,
`upgrade-1`, `upgrade-2` and `rollback`. Every claimed platform in `deploy/platforms.json` must
have a leg.

The ten named rehearsal steps map to components (a `recovery` entry is required from every start):

| Step | Component : step(s) |
|---|---|
| clean install | journey : `fetch`, `demo-up`, `ui:demo`, `env`, `up`, `health`, `verify` |
| protected access | operator : `protected-access`; recovery : `restore-clean-instance` |
| scoped sync | operator : `scoped-sync` |
| stale-data recovery | operator : `stale-data-recovery` |
| score explanation | operator : `score-explanation` |
| one reviewed PR | operator : `reviewed-pr` |
| verified pass | operator : `verified-pass` |
| audit review | operator : `audit-review` |
| backup restore | recovery : `backup-pre-upgrade`, `restore-clean-instance`, `rollback` |
| upgrade | recovery : `upgrade-1`, `restart-noop`, `upgrade-2` |

Recommendation:

- `no-go` — any required report or step missing or failed, a report not for the frozen
  candidate, a claimed platform without a leg, or an unreadable ledger.
- `hold` — none of the above, but any of: no release digest (local build); a gating claim not
  `verified`; an unsupported promise; an owner-held item open (always, until the owner's
  real-fleet run, testers and sign-off are recorded in a decision record — the record lists them).
- `ready-for-owner-decision` — otherwise. Never `go`.

## `promises [--ledger PATH] SURFACE…`

Lists every `<!-- claim: ID -->` marker whose claim is unknown or not `verified`, as
`<surface>:<line> <ID> <status>`. Exit 1 when any is listed. `--json` prints the list.

## `check-decision PATH [--ledger PATH]`

Validates a decision record (contracts/decision-record.md). Prints `promote: approved|not approved`
and `announce: approved|not approved`, then each problem as `D0NN <message>`. Exit 1 on any problem.

## `verify-public --version X.Y.Z --digest sha256:… [--repo ghcr.io/get2knowio/hangar] [--frozen FILE] [--platforms PATH] [--source-repo get2knowio/hangar]`

Anonymous and read-only:

1. the tag `X.Y.Z` resolves to `--digest` (`promotion.Registry.digest_of`);
2. the index at that digest lists every platform in `deploy/platforms.json`;
3. `docs/quickstart.md`, `deploy/quickstart/compose.yaml` and `deploy/quickstart/demo.compose.yaml`
   at `https://raw.githubusercontent.com/<source-repo>/vX.Y.Z/…` are fetched; each Compose file
   names `ghcr.io/get2knowio/hangar:X.Y.Z`; with `--frozen`, each file's git blob id equals the
   frozen one.

Prints a JSON record `{result: verified|mismatch, version, digest, checks: [{check, ok, observed}]}`.
Exit 0 verified, 1 mismatch, 3 network/registry error.
