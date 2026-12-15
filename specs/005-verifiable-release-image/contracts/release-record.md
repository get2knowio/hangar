# Contract: release record (`release-record.json` / `release-record.md`)

Produced by `scripts/release/release_record.py build`, attached to the GitHub Release and uploaded as a run artifact.

```json
{
  "schema_version": 1,
  "repository": "ghcr.io/get2knowio/hangar",
  "tag": "v0.3.12",
  "version": "0.3.12",
  "prerelease": false,
  "source_sha": "<40 hex>",
  "candidate_tag": "candidate-<sha12>-<run_id>-<attempt>",
  "digest": "sha256:<64 hex>",
  "platform_digests": {"linux/amd64": "sha256:…", "linux/arm64": "sha256:…"},
  "run_url": "https://github.com/<owner>/<repo>/actions/runs/<id>",
  "gates": {"checks": "success", "scan": "success", "smoke": "success", "decide": "success", "verify-signature": "success"},
  "vulnerabilities": {"linux/amd64": {"critical": 0, "high": 0, "medium": 3, "low": 9, "ignored": 0}},
  "aliases": [{"alias": "latest", "target_version": "0.3.12", "previous_digest": "sha256:…|null", "action": "move"}],
  "attestations": {"sbom": "in-index (BuildKit SPDX)", "provenance": ["in-index (BuildKit, mode=max)", "GitHub artifact attestation (Sigstore-signed)"], "signature": "cosign keyless"},
  "verify": {"pull": "…", "signature": "…", "provenance": "…", "sbom": "…", "buildkit_provenance": "…"},
  "assurances_not_provided": ["…"],
  "generated_at": "<ISO-8601 UTC>"
}
```

Validation: `digest` and every platform digest are `sha256:` + 64 lowercase hex; `source_sha` is 40 lowercase hex; `version` equals `tag` without `v`. The Markdown rendering has sections: Identity, Platforms, Verify (copy-paste commands), Gates, Vulnerabilities, Aliases (with previous digest = previous known-good), Assurances not provided.
