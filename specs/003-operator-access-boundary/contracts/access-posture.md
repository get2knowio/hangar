# Contract: Access posture and credential endpoints

All paths are under `/api/v1` and behind the access middleware. OpenAPI source of truth:
`specs/001-fleet-control-plane/contracts/openapi.yaml` (schemas `AccessPosture`,
`CredentialUpdate`, `ConnectionCard` additions).

## `GET /access` → 200 `AccessPosture`

```jsonc
{
  "mode": "forward-auth",            // forward-auth | oidc | disabled
  "selector": "HANGAR_ACCESS_MODE",  // or "HANGAR_FORWARD_AUTH" (legacy)
  "evaluation": false,               // true iff mode == disabled
  "bind": { "host": "0.0.0.0", "public": true, "public_bind_allowed": true },
  "identity": {                      // who may enter (names only)
    "allowed_users": ["alice"], "allowed_groups": [], "user_header": "Remote-User"
  },
  "proxy_trust": { "cidrs": ["10.0.5.0/24"], "secret_configured": true },
  "oidc": null | {
    "issuer": "https://idp/…", "redirect_url": "…" | null,
    "tls": "system" | "ca-bundle" | "disabled",
    "session_max_age_seconds": 28800, "cookie_secure": true
  },
  "encryption": { "status": "fernet", "previous_configured": false, "can_store": true },
  "credentials": { "ok": 2, "missing": 0, "unreadable": 0, "demo": 3 },
  "ignored": ["HANGAR_OIDC_ALLOWED_USERS"],
  "warnings": [ { "code": "ignored-setting", "message": "…" } ]
}
```

Invariants: never contains the value of `HANGAR_SECRET_KEY`, `HANGAR_SECRET_KEY_PREVIOUS`,
`HANGAR_SESSION_SECRET`, `HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_OIDC_CLIENT_SECRET`,
`HANGAR_WEBHOOK_SECRET`, `HANGAR_POSTGRES_PASSWORD`, or any stored credential.

Warning codes: `evaluation-mode`, `public-bind`, `ignored-setting`, `broad-proxy-cidr`,
`legacy-selector`, `derived-key`, `no-encryption-key`, `unreadable-credentials`,
`oidc-tls-disabled`, `insecure-cookie`, `derived-redirect`.

## `PUT /providers/{connection_id}/credential` → 200 `ConnectionCard`

Body `CredentialUpdate`: `{ "credential"?: string, "webhook_secret"?: string, "clear_webhook_secret"?: bool }`
(at least one field). Errors: 404 unknown connection; 400 demo connection or empty body;
409 no usable encryption key.

## `ConnectionCard` additions

`demo: boolean`, `credential_status: "demo" | "ok" | "missing" | "unreadable"`.

## `POST /providers` change

400 when no credential (direct or reused) is supplied (#205). 409 when no usable key.

## Error mapping (global)

`CredentialEncryptionError` (no usable key) → 409 `{detail}`;
`CredentialUnreadableError` → 409 `{detail}`; `CredentialMissingError` → 409 `{detail}`.
Details name the variable or action, never a value.
