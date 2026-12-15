# Quickstart: Using the release qualification ledger

All commands run from the repository root with Python ≥ 3.12, the same interpreter as the backend. No dependencies are needed.

## 1. See what is unproven (no tools needed)

Open `docs/release/LEDGER.md`. The **Needs attention** section lists every contradicted, failed and unverified claim, along with its owner, missing proof and follow-up (SC-004).

## 2. Validate the ledger

```bash
python scripts/release_ledger.py check
# ledger OK: <n> claims (<v> verified, <u> unverified, <f> failed, <c> contradicted), <m> matrix rows
```

CI runs the same validation through `pytest` (`backend/tests/unit/test_release_ledger.py`). It rejects a malformed ledger or a stale `LEDGER.md`.

## 3. Compare the release candidate (credential-free)

```bash
python scripts/release_ledger.py compare
```

This prints a `[candidate]` TOML block with the release tag and commit, the main commit, how many commits main is ahead, and the digest of every moving tag, each marked with whether it matches the release. To record a new comparison:
1. Move the current `[candidate]` table in `docs/release/ledger.toml` to the top of `[[candidate_history]]`.
2. Paste the new block as `[candidate]`.
3. Update the `REL-TAGS` / `REL-CANDIDATE` claims if the observation changed.
4. Run `render --write`, then `check`.

To verify by hand, which needs `curl` and `python3` only:

```bash
T=$(curl -s "https://ghcr.io/token?scope=repository:get2knowio/hangar:pull" | python3 -c 'import json,sys;print(json.load(sys.stdin)["token"])')
curl -sI -H "Authorization: Bearer $T" -H 'Accept: application/vnd.oci.image.index.v1+json' \
  https://ghcr.io/v2/get2knowio/hangar/manifests/latest | grep -i docker-content-digest
```

## 4. Add evidence from a later spec (02–13)

1. Find the claim id in `LEDGER.md`, or add a new `[[claim]]` with `status = "unverified"`, an owner, and a follow-up.
2. Append an `[[claim.evidence]]` item with the date, class (`mocked` | `packaged` | `real-provider` | `inspection`), the sanitized environment, the repeatable steps, the expected and observed results, the revision, and the digest (required for packaged or real-provider evidence).
3. Set `status` from what was observed: `verified` only if the observed result meets the expected one at the current candidate revision.
4. Run `python scripts/release_ledger.py render --write && python scripts/release_ledger.py check`, then commit both files.

## 5. Re-qualify after the candidate changes

When `[candidate]` moves to a new revision or digest, every `verified` claim whose evidence is `packaged` or `real-provider` goes back to `unverified` until it is re-run against the new digest. Mocked and inspection evidence must be re-observed at the new revision before a claim can stay verified.

## 6. Sanitize

Never paste tokens, private keys, private repository names, internal hostnames or personal data. Use disposable or public repositories, describe hosts generically (for example "GHES 3.x on maintainer lab host"), and point to private originals as `artifact = "private: <where>"`. `check` rejects secret-shaped strings (rule L016).
