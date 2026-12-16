# Release qualification

This directory holds the evidence behind Hangar's beta announcement. It answers one question honestly: *which launch claims are proven, against which release, by what kind of evidence?*

Current state: open [`LEDGER.md`](LEDGER.md) and read **Needs attention**. No tooling is required.

## Files

| File | Role |
|---|---|
| `ledger.toml` | **Source of truth.** Hand-edited. Candidate, claims, support matrix, scope decision, pending changes. |
| `LEDGER.md` | **Generated** from `ledger.toml` by `render --write`. Never edit it by hand. |
| `../../scripts/release_ledger.py` | Standard-library-only tool: `check`, `render`, `compare`. |
| `../../backend/tests/unit/test_release_ledger.py` | Runs `check` against the committed ledger on every pull request and proves each rule rejects a broken ledger. |
| `image-verification.md` | How releases are gated, signed and promoted; verify an image, find the previous known-good digest, roll back, retry, rehearse. Spec 005. |
| `vulnerability-triage.toml` | Reviewed vulnerability exceptions the release scan honours (each with a reason, a reviewer and an expiry). |
| `go-no-go.md` | Freeze a candidate, rehearse it, decide, verify what the public can reach, then announce; launch coverage and the pause, warn, withdraw and recovery triggers. Spec 017. |
| `decision-record.template.toml` | The owner's go/no-go decision record, with separate promote and announce approvals; checked by `scripts/release/go_no_go.py check-decision`. |
| `announcement-draft.md` | The announcement draft, never posted from the repository; every promise names the ledger claim behind it. |
| `tester-feedback.template.md` | What a tester records: path, timings, problems and whether they block. |

The schema and the rules (L001-L018) are in `specs/002-beta-release-qualification/contracts/ledger-schema.md`.

## Status semantics

| Status | Meaning |
|---|---|
| `verified` | Evidence at the **current candidate revision** meets the expected result. Needs a revision and at least one evidence item with an observed result. |
| `unverified` | Nothing has been run that proves or disproves it. The default. Needs a follow-up. |
| `failed` | A test or run was executed and its observed result differed from the expected one. |
| `contradicted` | Current artifacts (code, docs, registry) disagree with the promise. Both the promise and the observation are recorded. |

Every claim that is not `verified` links a follow-up: `#<n>` (an issue or PR) or `spec <NN>` (the later "Before We Announce" spec that owns it). An empty `names = []` on a test pointer means the whole file is cited.

## Evidence classes

| Class | What it is | What it can support |
|---|---|---|
| `mocked` | An in-process test with faked providers (TestClient, respx). | Nothing toward `supported`. Shows the code path exists. |
| `packaged` | A run of the built image, bound to its digest. | A `verified` runtime claim (needs `digest`). |
| `real-provider` | A run against a real provider instance, bound to a digest. | A `verified` provider claim (needs `digest`). |
| `inspection` | Reading code, docs or public registry metadata without running the product. | `contradicted` and `failed`. It may support `verified` **only** for claims that are themselves about an artifact or document (for example "the image index lists arm64"). **Reviewer rule:** do not accept `inspection` evidence for a runtime-behavior claim. The tool cannot tell the difference, so reviewers must. |

A matrix row may be `supported` only if a referenced claim is `verified` with `packaged` or `real-provider` evidence (rule L011). Today no row is supported.

## Compare the release candidate (no credentials)

```bash
python scripts/release_ledger.py compare
```

This prints a `[candidate]` block: the latest release and its commit, the `main` commit, how far `main` is ahead, and the index digest and platforms of `latest`, the major tag, the major.minor tag and the full version, each marked with whether it matches the release. It uses only anonymous GitHub REST and GHCR endpoints and never reads `GITHUB_TOKEN`. A failed registry lookup is recorded as `digest = "unresolved"`; a failed release lookup exits 3.

To record a new comparison: move the current `[candidate]` table (with its `[[candidate.tags]]`) to the top of `[[candidate_history]]`, paste the new block as `[candidate]`, update `REL-CANDIDATE` and `REL-TAGS`, then run `render --write` and `check`. `compare` always emits `id = "cand-YYYY-MM-DD"` for today; if a candidate with that id already exists (a second comparison on the same day), add the next free suffix (`cand-YYYY-MM-DD-2`, `-3`, …) before pasting, or `check` reports a duplicate id (L004).

By hand, with `curl` and `python3` only:

```bash
T=$(curl -s "https://ghcr.io/token?scope=repository:get2knowio/hangar:pull" | python3 -c 'import json,sys;print(json.load(sys.stdin)["token"])')
curl -sI -H "Authorization: Bearer $T" -H 'Accept: application/vnd.oci.image.index.v1+json' \
  https://ghcr.io/v2/get2knowio/hangar/manifests/latest | grep -i docker-content-digest
```

## Add or update a claim (specs 02-13)

1. Find the claim id in `LEDGER.md`, or add a `[[claim]]` with `status = "unverified"`, an owner, a role, a `missing_proof` and a follow-up.
2. Append an `[[claim.evidence]]` item: date, class, sanitized environment, repeatable steps, expected and observed results, the revision, and the digest (required for `packaged` and `real-provider`).
3. Set `status` from what was observed. Use `verified` only if the observed result meets the expected one at the current candidate revision. Never record a status the evidence does not support.
4. Run `python scripts/release_ledger.py render --write && python scripts/release_ledger.py check`, and commit both files.

## Re-qualify when the candidate changes

When `[candidate]` moves to a new revision or digest, every `verified` claim backed by `packaged` or `real-provider` evidence goes back to `unverified` until it is re-run against the new digest. Mocked and inspection evidence must be re-observed at the new revision. The `[[pending]]` entries list open PRs and backlogs that would move the candidate; none is assumed merged.

## Change the scope decision

The adopted decision in `[[decision]]` lists what the beta includes and excludes and which claims gate the announcement. The announcement is blocked while any gating claim is not `verified`. Scope may be reduced only by adding a **new dated decision** that sets the previous one to `superseded` (the new one goes first). Editing `gating` in place is not a way to reduce scope.

## Sanitization

Never record tokens, private keys, private repository names, internal hostnames or personal data. Use disposable or public repositories, describe hosts generically (for example "GHES 3.x on a maintainer lab host"), and point to private originals as `artifact = "private: <where>"`. `check` rejects secret-shaped strings (rule L016), but it cannot recognise a private hostname, so review for that too.
