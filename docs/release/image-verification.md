# Verifying, choosing and rolling back a Hangar image

This page is for operators who pull `ghcr.io/get2knowio/hangar` and for maintainers who cut
releases. Every command here works without registry credentials unless it says otherwise.

The pipeline that produces these images is `.github/workflows/release.yml`. It is specified in
`specs/005-verifiable-release-image/`.

## What a release is

A reviewed commit on `main` gets a tag `vX.Y.Z` (or a prerelease, `vX.Y.Z-rc.N`). The tag push
builds **one** multi-platform image, once, and pushes it under an immutable candidate tag
`candidate-<commit12>-<run>-<attempt>`. Every gate then tests that exact digest:

| Gate | What it proves |
|---|---|
| `prepare` | The tag is a valid version, its commit is on `main`, and the backend and frontend package versions equal the tag. The vulnerability triage file is valid and has no expired entry. |
| `checks` | The full CI workflow (`ci.yml`) at that commit: backend lint, types and tests; frontend lint, tests and a production build; the generated TypeScript matches the OpenAPI contract; installs are hash-locked. |
| `build` | One image index carrying exactly the platforms in `deploy/platforms.json`, with a BuildKit SBOM and provenance (`mode=max`). |
| `scan` | Per platform: grype finds no **fixable** high or critical vulnerability outside the reviewed exceptions in `docs/release/vulnerability-triage.toml`. |
| `smoke` | Per platform, **on native hardware**: anonymous pull, platform check, upgrade from the current `latest`, start, database at the packaged migration head, health, reported version, the SPA in a real browser, a data write, and all of it again after a restart. |
| `decide` | The promotion plan: the version tag is new (or already this digest), and which aliases move. |
| `sign`, `verify-signature` | cosign keyless signature (index and every platform manifest) and a GitHub build provenance attestation, then verified anonymously against the exact workflow identity. |

Only then does `publish` copy the tested manifest, byte for byte, to the version tag and move
the aliases. It writes a GitHub Release with `release-record.json` and `release-record.md`
attached. `verify-published` then pulls the version tag anonymously on each platform and
checks the digest and signature again.

If any gate fails, `publish` does not run, and nothing a user pulls changes.

## Tags and the promotion rule

| Tag | Points at | Moves? |
|---|---|---|
| `X.Y.Z`, `X.Y.Z-rc.N` | That release. | **Never.** A different digest for an existing version is refused (`conflict`). Re-running a release is a no-op. |
| `latest` | The highest stable version. | Yes, when a higher stable version is published. |
| `X` | The highest stable `X.*.*`. | Yes, within its major line. |
| `X.Y` | The highest stable `X.Y.*`. | Yes, within its minor line. |
| `candidate-*` | One build of one run. | Never. Not for deployment: it may not have passed its gates. |

Prereleases never move an alias. A patch to an older line (for example `0.2.9` after `0.3.0`)
moves only `0.2` and leaves `latest` and `0` alone. Aliases are recomputed from all version tags
on every promotion, so the result does not depend on which run finishes first. This is the fix
for issue #202, where an older build finishing last left `latest`, `0` and `0.3` on `0.3.6`.

**Pin a digest in production.** Tags are for discovery.

## Verify an image

Each release's `release-record.md` prints these commands with the values filled in. Replace
`<tag>` (for example `v0.5.4`) and `<digest>` (the index digest, `sha256:…`).

```bash
IMAGE=ghcr.io/get2knowio/hangar
TAG=<tag>
DIGEST=<digest>

# 1. The tag still points at the digest in the release record.
python scripts/release/promotion.py verify --repo "$IMAGE" --digest "$DIGEST" --tags "${TAG#v}"

# 2. Signature: made by this repository's release workflow, at this tag.
cosign verify "$IMAGE@$DIGEST" \
  --certificate-identity "https://github.com/get2knowio/hangar/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# 3. Build provenance (GitHub artifact attestation stored next to the image).
gh attestation verify "oci://$IMAGE@$DIGEST" --repo get2knowio/hangar \
  --signer-workflow get2knowio/hangar/.github/workflows/release.yml --bundle-from-oci

# 4. SBOM and BuildKit provenance attached to the index.
docker buildx imagetools inspect "$IMAGE@$DIGEST" --format '{{ json .SBOM }}'
docker buildx imagetools inspect "$IMAGE@$DIGEST" --format '{{ json .Provenance }}'
```

`gh attestation verify` needs a logged-in `gh`; the others need nothing.

## Find the previous known-good image

```bash
python scripts/release/promotion.py known-good
```

This lists every stable version with its digest and status, and names `current` (what `latest`
points at) and `previous_known_good`. A version is `promoted` only if its GitHub Release carries
a `release-record.json` from this pipeline and the record's digest is still what the tag
resolves to. Releases from before the pipeline are `legacy-unverified` and are never reported
as known-good.

The release record of each release also lists, per alias, the digest it pointed at before the
promotion.

## Roll back

Roll back by digest. Do not retag.

1. Find the digest: `promotion.py known-good`, or the `release-record.md` of the release you
   want.
2. Verify it (above).
3. Deploy `ghcr.io/get2knowio/hangar@<digest>`.
4. Check the database. Migrations only go forward: an older image on a database that a newer
   image migrated may refuse to start. Restore the database backup taken before the upgrade, or
   roll forward with a fixed release.

To take a bad release off `latest`, publish a fixed higher version. Aliases follow the highest
version, so a lower version cannot be made `latest` through the pipeline.

## Retries, bursts and rehearsals

- **Retry.** Use **Re-run failed jobs**. It keeps the candidate that the earlier jobs built and
  tested, and promoting the same digest again is a `noop` for anything already written.
  **Re-run all jobs** builds a new candidate; builds are not reproducible, so if the version tag
  was already written, `decide` refuses the new digest with `conflict` rather than replacing the
  tested image. To ship a fix, cut a new version.
- **Bursts.** `publish` runs one at a time across the repository (`ghcr-promotion`). GitHub keeps
  only one waiting run per group, so if three tags are pushed together, the middle one's
  `publish` can be cancelled while waiting. Re-run that workflow run; it converges to the same
  result as if it had never been cancelled.
- **Rehearsal.** Actions → Release → Run workflow on `main`. Every gate runs against a real
  candidate and `decide` prints the plan; nothing is signed or promoted. If the package version
  is already released, `decide` reports the conflict a tag push would hit and still succeeds.
  With `inject_gate_failure` checked, the smoke gate fails on purpose and `decide`, `sign` and
  `publish` are skipped: this is the proof that a failed gate blocks promotion.

Candidate tags accumulate in the package. They are safe to delete from the package settings
once the release that used them is published; nothing points at them.

## Repairing the aliases from issue #202 (owner action)

Before this pipeline, `latest`, `0` and `0.3` were left on `0.3.6`
(`sha256:44449ec0…`) while the newest release was `0.3.11` (`sha256:fd57a43e…`). The first
release through the pipeline, 0.4.0 (2026-12-22), repaired them, and 0.5.0 (2026-12-23),
0.5.1 (2026-12-24), 0.5.2 (2026-12-26), 0.5.3 (2026-12-27) and 0.5.4 (2026-12-31) each moved them
on in one publish: `latest`, `0` and `0.5` now point at 0.5.4, `0.4` at 0.4.0 and `0.3` at 0.3.11 (ledger claim `REL-TAGS`). If an alias ever drifts again,
either of these fixes it:

- **Cut the next release** through the new pipeline. Its `publish` recomputes every alias from
  the version tags, so each alias lands on the highest version of its line.
- **Realign now**, from a maintainer machine. Dry run first:

  ```bash
  python scripts/release/promotion.py realign
  ```

  It prints, for each alias, the current digest, the digest it should have and the action. Then
  apply it with a token that has `write:packages` for `get2knowio/hangar`:

  ```bash
  export GHCR_PUSH_TOKEN=<token>   # never paste it into a file or an issue
  python scripts/release/promotion.py realign --apply --token-env GHCR_PUSH_TOKEN
  python scripts/release_ledger.py compare           # every alias now matches the highest version of its line
  ```

  The realign copies the existing manifests by digest. It builds nothing and moves no version
  tag.

After either, record the `compare` output in `docs/release/ledger.toml` (claim `REL-TAGS`).

## Platforms

The claimed platforms are listed in `deploy/platforms.json`: `linux/amd64` and `linux/arm64`,
each with a native GitHub-hosted runner. A platform is published only if it passed the smoke
gate on its own hardware. Adding a platform means adding a native runner for it; an emulated run
is not accepted as proof.

## Assurances not provided

These are not claimed, for any release. The release record repeats this list.

- **Reproducible builds.** Rebuilding the same commit is not claimed to give the same digest;
  only the promoted digest is attested.
- **A formal supply-chain (SLSA) level.** Provenance is generated and signed, but no SLSA build
  level is claimed.
- **A signed SBOM.** The SBOM is attached to the image index by the builder and covered by the
  build provenance, but is not separately signed.
- **VEX statements.** Vulnerability triage decisions are recorded in the repository, not
  published as VEX.
- **A pinned build backend.** Runtime dependencies are hash-locked; the wheel's build backend is
  resolved at build time.
- **Emulated architectures.** Only platforms smoke-tested on native hardware are published; none
  is claimed on the strength of an emulated build.
- **Images published before this pipeline (0.3.11 and earlier).** They carry no signature or
  provenance and are never reported as known-good.
