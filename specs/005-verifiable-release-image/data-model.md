# Data Model: Verifiable Release Image

No database or API schema changes. The entities below live in workflow outputs, registry state, repository files and release assets.

## ReleaseTag
- `ref_name` (string): pushed tag, e.g. `v0.3.12`, `v0.4.0-rc.1`, `v0.4.0rc1`.
- `version` (string): `ref_name` without the leading `v`; used verbatim as the registry version tag.
- `prerelease` (bool): true when a suffix is present (`-rc.1`, `-beta.2`, `rc1`, `a1`, `b1`, `dev1`, …).
- `major`, `minor`, `patch` (int).
- **Validation**: `^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*|(?:a|b|rc|alpha|beta|pre|preview|dev)\.?\d+)?$`; anything else is refused (exit 2).

## Candidate
- `repository` (string): `ghcr.io/<owner>/<repo>` lowercased.
- `candidate_tag` (string): `candidate-<sha12>-<run_id>-<run_attempt>`; unique, never reused.
- `digest` (string): `sha256:<64 hex>` index digest.
- `platform_digests` (map platform → digest): from the index, attestation entries (`unknown/unknown`) excluded.
- `source_sha` (string, 40 hex), `version`.

## PromotionPlan (output of `promotion.py plan`)
- `version_tag`: `{tag, action: create|noop|conflict, current_digest|null}`.
- `aliases`: list of `{alias, target_version, target_digest, current_digest|null, action: create|move|noop}`; empty for prereleases.
- `stable_versions`: sorted list of stable version tags observed (plus the version being promoted when stable).
- **Invariants**: `conflict` ⇒ promotion fails with no writes; an alias's `target_version` is the highest stable version in its line; no alias ever targets a prerelease.

## ReleaseRecord (see contracts/release-record.md)
- tag, version, prerelease, source_sha, repository, index digest, platform digests, candidate tag, run URL, SBOM/provenance/signature locations, verification commands, gate results, vulnerability summary, aliases moved with previous digests, assurances not provided, generated_at.

## TriageEntry (`docs/release/vulnerability-triage.toml`, `[[finding]]`)
- `id` (string, required): `CVE-…`, `GHSA-…`, or another scanner identifier.
- `package` (string, optional).
- `statement` (string, required, non-empty): why it is acceptable.
- `owner` (string, required, `@handle`).
- `recorded` (date, required), `expires` (date, required, `recorded < expires ≤ recorded + 90 days`).
- **State**: live while `today ≤ expires`; expired entries are reported and are NOT rendered as ignores.

## ClaimedPlatform (`deploy/platforms.json`)
- list of `{platform: "linux/amd64"|"linux/arm64", runner: string}`; the only place the claimed set is declared.
