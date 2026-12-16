# Data Model: First Fleet Connection

No schema change.

- **ConnectionRow.repo_allowlist** (existing JSON): `null` = all · `[]` = none · `[..]` = subset.
- **ConnectionCard** (API, derived): `+ selection: all|subset|none`, `+ capabilities: [Capability]`,
  `+ unavailable_capabilities: [{capability, needs}]`, `+ connection_path: string`,
  `+ path_verified_live: bool`.
- **SyncReason** (enum): `+ credential_rejected`.
- **ConnectionPath** (provider-owned, static): `id, label, provider_type, hermetic_tests[],
  live_verified (false), note`.
- **SignalPermission** (provider-owned, static): `check_ids[], signal, app_permission,
  fine_grained, classic_scope, gitea_scope, verified`.
