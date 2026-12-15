# Contract: `scripts/release/promotion.py`

Stdlib only. Exit codes: 0 success, 1 check failed, 2 usage/invalid input, 3 registry/network error.

| Command | Inputs | Output / effect |
|---|---|---|
| `classify --tag vX [--github-output PATH]` | tag | JSON `{version, prerelease, major, minor, patch}`; appends `key=value` lines to PATH |
| `check-versions --version V --pyproject P --package-json J` | | exit 1 naming each mismatch; pyproject skipped when `version` is in `project.dynamic` |
| `normalize --version V` | | PEP 440-normalized form (`0.4.0-rc.1` → `0.4.0rc1`) |
| `index --repo R --digest D` | anonymous | JSON `{platform: digest}` |
| `plan --repo R --version V --digest D [--prerelease]` | anonymous read | PromotionPlan JSON; exit 1 on `conflict` |
| `publish --repo R --version V --digest D [--prerelease] --token-env NAME` | write token from env | writes version tag then aliases by exact-bytes retag; re-plans after the version write; prints applied plan JSON |
| `verify --repo R --digest D --tags t1,t2` | anonymous | exit 1 if any tag ≠ digest |
| `known-good --repo R [--releases-repo O/R]` | anonymous | stable promoted versions with digests (newest first), the current `latest`, and the previous known-good version/digest (from release records attached to GitHub Releases); legacy versions without a record are marked `legacy-unverified` |
| `realign --repo R [--apply --token-env NAME]` | | computes the alias plan over existing stable tags (no version write); dry-run unless `--apply` |

## Alias rule (pure function `compute_aliases(stable_versions) -> {alias: version}`)
- `latest` → max(stable_versions)
- for each major M present: `M` → max(v with v.major == M)
- for each (M, m) present: `M.m` → max(v with v.major == M and v.minor == m)
- prerelease versions are never inputs.
