# Go/no-go: rehearse a frozen candidate, decide, verify, then announce

This is the procedure between "a release candidate exists" and "the announcement is posted". It
is specified in `specs/017-go-no-go-rehearsal/`. It **stops at a recommendation**: nothing in the
repository promotes an image, tags a release or posts an announcement on its own, and the tooling
never recommends `go`. Publication happens only when the owner signs a decision record with an
explicit **promote** approval and, separately and later, an explicit **announce** approval.

What stays the owner's (tracked in [#251](https://github.com/get2knowio/hangar/issues/251)): the rehearsal against the final release digest
with an authorized real fleet, the testers, and sign-off with both approvals.

## 1. Freeze

A rehearsal is about one candidate. Freeze, together:

| Input | How it is frozen |
|---|---|
| The image | Its digest (`ghcr.io/get2knowio/hangar@sha256:…`). A local build is recorded by image ID and is **not** a release digest: a record built from one is at most `hold`. |
| The docs | The git tree id of `docs/` at the candidate revision, plus the blob ids of `docs/quickstart.md` and the two quickstart Compose files. |
| The announcement | The blob id of [`announcement-draft.md`](announcement-draft.md). |
| The ledger | The blob id of [`ledger.toml`](ledger.toml). |

```bash
python3 scripts/release/go_no_go.py freeze --image ghcr.io/get2knowio/hangar@sha256:<digest> \
  --platform linux/amd64 --out gng/frozen-inputs.json
```

Any later change to a frozen input is a new candidate (see "Fix blockers" below).

## 2. Rehearse

The **Go/no-go rehearsal** workflow (`.github/workflows/go-no-go.yml`) runs on every pull request
and on `main` against the image built from the commit, and on demand against a pushed candidate:
Actions → *Go/no-go rehearsal* → *Run workflow* with `image` set to the frozen digest. It pulls
the candidate anonymously and changes nothing it rehearses. Each claimed platform
(`deploy/platforms.json`) gets its own leg on native hardware.

| Rehearsal step | What the automation proves, on the frozen image | Component | What stays the owner's |
|---|---|---|---|
| Clean install | The quickstart guide's own blocks from an empty directory: demo, real instance, health, restart, leaving the demo (spec 014). | `scripts/quickstart/run_journey.py` | A first-time person following the published guide. |
| Protected access | Forward-auth with a proxy secret: no headers, an identity without the secret, a wrong secret and another user are refused; the configured operator is admitted. Again on a restored instance. | `operator_rehearsal.py`, `rehearse.py` | Your own proxy or OIDC provider in front of the final digest. |
| Scoped sync | A connection with a repository subset observes exactly the selected repositories; an unknown connection is refused. | `operator_rehearsal.py` | Your real fleet's selection. |
| Stale-data recovery | With the provider stopped, a sync fails with a named reason, the last good snapshot stays and is flagged stale; after the provider returns, the next sync is fresh. | `operator_rehearsal.py` | — |
| Score explanation | The score's counts add up and the per-check statuses reproduce them; a failing check carries its evidence. | `operator_rehearsal.py` | Whether the explanation makes sense to a tester. |
| One reviewed PR | The PR opened from the approved preview has the previewed branch, base and content, the default branch did not move, and a repeat is idempotent. | `operator_rehearsal.py` | A human review of a real fix PR on your fleet. |
| Verified pass | Before the merge "Check with provider" is still failing; after a separate reviewer merges, a fresh read records `verified` at the merge commit. | `operator_rehearsal.py` | The same on GitHub.com. |
| Audit review | The audit holds exactly the four entries for that fix, in order, attributed to the operator, naming the PR. | `operator_rehearsal.py` | — |
| Backup restore | Backup before upgrade, restore into a clean isolated instance, roll back (spec 007). | `scripts/ops/rehearse.py` | The same with your production key and volume. |
| Upgrade | From each starting release in `deploy/upgrade-starts.json` (v0.3.11 pre-Alembic, v0.4.0 and v0.5.0 Alembic-managed), restart without a new migration, upgrade again from the backup (spec 007). | `scripts/ops/rehearse.py` | — |

The **authorized test fleet** in the automation is a disposable real Gitea 1.24.6 server the run
starts on the runner and provisions itself (one organization, three repositories, an operator
account for Hangar's token and a separate reviewer account that merges). It is real provider
software reached through Hangar's own adapter; nothing is mocked, and because the run created
everything it writes to, it is authorized to write. The demo provider cannot stand in for it:
demo connections are never synced, and a demo merge is recorded as `fixed` (simulated), never
`verified`.

### Optional paths

- **Platforms.** Every claimed platform gets a leg. A missing leg makes the record `no-go`.
- **Support-matrix rows.** Every row classified `supported` in the ledger is a promise and must
  be rehearsed against a real provider at the final digest (owner-held). Today no row is
  `supported`; the record lists every row and marks the others **not promised**. They must not
  appear in the announcement.

### Recording

The record job writes `go-no-go-record.json` and `.md` (also the job summary): the frozen inputs,
each step per platform with its outcome, seconds and the component steps behind it, every failure
with its error, unresolved risks (gating claims of the adopted decision that are not `verified`),
unsupported promises, owner-held items and optional paths. Every component report and container
log is uploaded; each run scans its files for the secrets it generated and fails if one appears.
Record tester feedback with [`tester-feedback.template.md`](tester-feedback.template.md), kept
private unless the tester agrees, and point to it from the decision record.

### The recommendation

| Value | When |
|---|---|
| `no-go` | A required report or step is missing or failed, a report is not for the frozen candidate, a claimed platform has no leg, or the ledger is unreadable or fails its own check. |
| `hold` | Every automated step passed, but something is open: a local build instead of a pushed digest, an unverified gating claim, an unsupported promise, or the owner-held items. |
| `ready-for-owner-decision` | Nothing automatable is open. |

There is no `go`. From CI the answer is at most `hold`, because the owner-held items are open
until the owner records them.

## 3. Fix blockers, re-run what they touch

A blocker is any `no-go` reason, a blocking tester report, or an unsupported promise the owner
will not delete. Fix it, then re-run, **on the final digest**, every step the change touches:

| What changed | Re-run |
|---|---|
| Product code, `deploy/Dockerfile`, a dependency or the lockfile (a new digest) | Everything: freeze again and run the whole workflow on the new digest. Packaged and real-provider evidence bound to the old digest no longer counts. |
| `docs/quickstart.md` or a quickstart Compose file | Freeze again; clean install; the tester steps that used the guide. |
| Other docs | Freeze again; `scripts/check_links.py`; the tester steps that used them. |
| `announcement-draft.md` | Freeze again; `go_no_go.py promises`. |
| `ledger.toml` | Freeze again; `release_ledger.py check`; `record`. |

`record` refuses a component report whose image or revision differs from the frozen inputs, so a
stale report cannot be mixed into a new candidate's record.

### Remove unsupported promises

```bash
python3 scripts/release/go_no_go.py promises docs/release/announcement-draft.md
```

Each line is a promise whose ledger claim is not `verified`. Prove it (the claim's
`missing_proof` says how) or delete the sentence. Do not soften the wording instead: the marker
stays with the promise. Run the same command over any other surface you mark with
`<!-- claim: ID -->`. The README is rewritten under spec 11; its promises are the ledger's
`README-*` claims.

## 4. Decide (owner)

Copy [`decision-record.template.toml`](decision-record.template.toml) and fill it in: owner,
candidate (from `frozen-inputs.json`), the recommendation it responds to, scope, every unresolved
risk with its owner, mitigation and who accepts it, public links, the rollback drill, tester
feedback, coverage and, at the end, the approvals. Check it:

```bash
python3 scripts/release/go_no_go.py check-decision decision.toml
```

The rules (`D001`–`D017`, `specs/017-go-no-go-rehearsal/contracts/decision-record.md`) include:
a **promote** approval names approver, date, the exact candidate digest and a statement; it is
refused while the recommendation is `no-go`, without a passing rollback drill, without any tester
feedback, with a blocking tester report or with a risk nobody accepted.

**Rollback drill.** Before promoting, deploy the candidate on a test host with a copy of real
data, then roll back to the previous known-good digest (`promotion.py known-good`) and restore the
pre-upgrade backup ([upgrade and rollback](../operations/upgrade-rollback.md)). Record the date,
both digests, the result and where the evidence is.

## 5. Promote, verify, then announce

1. **Promote** (owner): only with an approved promote entry, through the release pipeline
   ([image verification](image-verification.md)).
2. **Verify what the public can reach**, before anyone posts:

   ```bash
   python3 scripts/release/go_no_go.py verify-public --version X.Y.Z --digest sha256:<digest> \
     --frozen gng/frozen-inputs.json
   ```

   Anonymous and read-only. It checks that the tag resolves to the approved digest, that the
   index lists every claimed platform, and that `docs/quickstart.md` and both quickstart Compose
   files at the release tag are byte-identical to the rehearsed ones and pin the version. Exit 0
   verified, 1 mismatch, 3 network error. Record the JSON in the decision record's
   `[post_promotion]`. A mismatch means do not announce: find out why the public artifacts differ
   from the rehearsed ones.
3. **Announce** (owner): only with an approved announce entry. `check-decision` refuses it unless
   the promote approval is for the same digest, `post_promotion` is `verified` for that digest,
   every coverage slot is assigned, `unsupported_promises` is `0` and every public link is filled.

## 6. Watch the launch

### Coverage

The decision record assigns a person to each area for the **first day** (the 24 hours after the
announcement) and the **first week**:

| Area | Watch | First response |
|---|---|---|
| Install failures | New issues, the quickstart's error paths, `docker compose` failures reported against the release. | Reproduce on the frozen digest with the published guide; reply with the fix or a workaround. |
| Provider errors | Sync failures, `credential_rejected`, rate limits, enterprise hosts. | Ask for the connection card and last attempt (secret-free); check against the support matrix. |
| Incorrect writes | Any report of a PR, a settings change or an audit entry that should not exist, or a `verified` pass the repository does not show. | Treat as a possible withdraw trigger first; get the audit entry and PR URL. |
| Security reports | The route in [SECURITY.md](../../SECURITY.md). | Acknowledge within its target; never discuss details in public. |

### Triggers and actions

| Action | Trigger (any one) | What to do |
|---|---|---|
| **Pause outreach** (stop posting, replying with invitations, or promoting the release) | Two or more independent install failures with the same cause within 24 hours; any open security report not yet triaged; any open incorrect-write report; a provider error that breaks the included scope's read path. | Stop new outreach; keep answering existing reports. Resume when the cause is fixed or shown to be outside the included scope, and say so where you paused. |
| **Warn operators** (a pinned issue and a note on the GitHub Release; an advisory for security) | A confirmed defect that shows wrong state, loses a setting or breaks an upgrade, where a workaround or a safe recovery path exists; a provider change that degrades a documented path. | State the affected versions and digests, the symptom, the workaround, and when a fix is expected. |
| **Withdraw the release** | Any write that bypassed a pull request (a push or force-push to a default branch); a fabricated `verified` pass, audit entry or merged outcome; an access-boundary failure (a request admitted that should be refused); a credential exposed in logs, reports or the API; data loss on upgrade without a restorable backup; a confirmed critical vulnerability with no workaround. | Put a withdrawal notice, with the reason, at the top of the GitHub Release's notes; pause outreach; publish a fixed higher version (aliases follow the highest version, so `latest` moves only that way; version tags are never moved or deleted — see [image verification](image-verification.md)); publish recovery guidance. |
| **Publish recovery guidance** | Every withdraw; every warning that affects stored data, credentials or repositories. | Step by step: how to tell whether you are affected, how to roll back by digest and restore the pre-upgrade backup ([upgrade and rollback](../operations/upgrade-rollback.md), [backup and restore](../operations/backup-restore.md)), how to revoke and replace credentials, and how to find and close any pull request Hangar should not have opened. |

Each action is the owner's decision; the assignee who sees the trigger raises it immediately with
the evidence.
