# Contract delta: connection API (spec 013)

Authoritative shape: `specs/001-fleet-control-plane/contracts/openapi.yaml`.

- `GET /providers` → `+ connection_paths: ConnectionPath[]`.
- `ConnectionCard` → `+ selection`, `+ capabilities`, `+ unavailable_capabilities`,
  `+ connection_path`, `+ path_verified_live`.
- `SyncReason` → `+ credential_rejected`.
- `PUT /providers/{id}/repos` body `repos`: `null` ⇒ all, `[]` ⇒ none, list ⇒ subset.
  **Behavior change**: `[]` used to mean all.
- `POST /providers` `repo_allowlist`: same semantics.
- `GET /providers/github/app/new` `writable` default **false** (was true).
- `GET /providers/github/app/installed`: `installation_id` and `state` optional; 303 to
  `/providers?connect_status=approval_pending|reconnected|selection_updated` or
  `?connect_error=installation_incomplete|...`; `?connected=<id>` on a new connection.
