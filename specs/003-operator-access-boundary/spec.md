# Feature Specification: Operator Access Boundary and Stored-Credential Protection

**Feature Branch**: `003-operator-access-boundary`

**Created**: 2026-12-15

**Status**: Draft

**Input**: "Before We Announce" prompt 02, *Protect the single operator and stored credentials*:
"Specify the boundary between a local evaluation and a networked instance. Preserve explicit
loopback-only disabled mode with a visible warning. Document legacy selector precedence and
refuse ambiguous or incomplete protected configurations. For forward-auth and OIDC, define
who may enter, how the operator identity reaches audit records, logout and expiry, proxy
trust, TLS and private CA requirements. Trace every documented setting through the actual
Compose service. Make ignored restrictions visible before a user connects a provider.
Require a usable encryption key before storing live credentials. Cover replacement,
revocation, unreadable ciphertext and safe diagnostics for App keys, tokens, sessions and
webhook secrets. Acceptance tests on the packaged stack must show that the intended identity
succeeds, a second identity is denied, protected changes require an authorized session,
missing trust fails closed and no secret appears in responses, logs or exported support data.
Keep demo credentials and live credentials separate."

Issue closed by this spec: **#205** (a read-only connection with no credential is accepted and
served by the demo simulator). Release-ledger claims owned: `SC-007`,
`README-FAILCLOSED-STARTUP`, `README-CREDENTIAL-FAILCLOSED`, `README-ACCESS-MODES`,
`README-ENCRYPTION-AT-REST`, `README-COMPOSE-SETTINGS`.

## Clarifications

### Session 2026-12-15 (unattended; recommended answers auto-accepted)

- Q: When both `HANGAR_ACCESS_MODE` and the legacy `HANGAR_FORWARD_AUTH` are set, what wins?
  → A: `HANGAR_ACCESS_MODE` is canonical. If both are set and resolve to the **same** mode,
  start with a deprecation warning naming the legacy variable. If they resolve to
  **different** modes, refuse to start and name both values (ambiguous). An empty value is
  "unset" for both (Compose forwards unset variables as empty strings).
- Q: May a protected mode start with no identity restriction ("any authenticated identity")?
  → A: No. Hangar is single-operator: `forward-auth` requires `HANGAR_FORWARD_AUTH_ALLOWED_USER`
  and `oidc` requires `HANGAR_OIDC_ALLOWED_USERS` or `HANGAR_OIDC_ALLOWED_GROUPS`. An empty
  allowlist is an incomplete protected configuration and refuses startup. There is no
  opt-out knob.
- Q: May `forward-auth` start with neither a trusted CIDR nor a proxy secret?
  → A: No — refuse at startup (today it starts and rejects every request, which looks like an
  outage). A CIDR covering every address (`0.0.0.0/0`, `::/0`) is refused. A proxy secret
  shorter than 32 characters is refused. A CIDR broader than `/24` (IPv4) or `/64` (IPv6)
  with no proxy secret starts with a warning that the Docker bridge gateway — and therefore
  any host process reaching a published port — is inside it. The example Compose file stops
  defaulting the CIDR to `172.16.0.0/12`.
- Q: How does the bind gate see the real bind inside a container (the image runs uvicorn on
  `0.0.0.0` while `HANGAR_HOST` defaults to `127.0.0.1`)?
  → A: Hangar gets one launcher (`python -m hangar`) that binds exactly `HANGAR_HOST:HANGAR_PORT`,
  so the gate and the socket read the same value. The image sets `HANGAR_HOST=0.0.0.0` and
  runs the launcher; Compose files set `HANGAR_ALLOW_PUBLIC_BIND=true` explicitly with a
  comment that exposure is then governed by the loopback-only `ports:` publish. A container
  run without that acknowledgement refuses to start. This is an upgrade-visible change and
  is recorded in the CHANGELOG.
  *Amended at merge:* Constitution III forbids binding a public **interface**, and a wildcard
  bind covers every interface of its network namespace, so `0.0.0.0`/`::` counts as public only
  when one of those interfaces has a public address, or they cannot be read (fail closed). In a
  bridge-networked container (Hola, Compose) `forward-auth` and `oidc` therefore start without the
  acknowledgement; `disabled` still needs it, being loopback-only (FR-004).
- Q: Is `disabled` (evaluation) mode allowed on a non-loopback bind?
  → A: Only with `HANGAR_ALLOW_PUBLIC_BIND=true`, a loud startup warning, and a persistent
  in-app banner. On a loopback bind it starts with the warning and banner only.
- Q: May the OIDC session be signed with `HANGAR_SECRET_KEY` when `HANGAR_SESSION_SECRET` is unset?
  → A: No. `oidc` requires a dedicated `HANGAR_SESSION_SECRET` of at least 32 characters that
  differs from `HANGAR_SECRET_KEY`. Rotating one must never silently rotate the other.
- Q: What is a "usable" encryption key?
  → A: A generated Fernet key, or (backward compatibility) any other secret of at least 32
  characters, which is folded into a key and reported as `derived` with a warning to rotate.
  A set key that is neither is unusable and refuses startup. An unset key lets an evaluation
  instance start, but every attempt to store a live credential is refused with a clear 409.
- Q: How is the encryption key replaced?
  → A: `HANGAR_SECRET_KEY_PREVIOUS` holds the old key. Hangar decrypts with either key and, at
  startup, re-encrypts every stored secret (connection tokens/App keys, connection webhook
  secrets, App-registration keys/webhook/client secrets) under the current key, logging only
  counts. The previous key is decrypt-only and may be a legacy short secret.
- Q: What counts as revocation inside Hangar?
  → A: Credentials: the operator replaces a connection's credential or webhook secret, clears a
  per-connection webhook secret, or removes the connection (upstream revocation at the
  provider surfaces as a failing/stale connection, never a fallback). Sessions: logout clears
  the cookie; every request re-checks the session's identity against the current allowlist
  and expiry; rotating `HANGAR_SESSION_SECRET` invalidates every session. Webhook secrets:
  replace/clear per connection; an unreadable per-connection secret refuses the delivery and
  never falls back to the global secret.
- Q: How are demo and live credentials kept separate (#205)?
  → A: A connection is either a **demo fixture** (flag set only by the seed) or a **live**
  connection. Live connections must carry a credential at creation; demo fixtures never carry
  one and cannot be given one. Only demo fixtures are served by the demo simulator. A live
  connection whose credential is missing or unreadable fails closed with a named status.
  Existing credential-less rows are backfilled as demo fixtures, because the simulator is
  what has been serving them — the honest label.
- Q: What is "exported support data"?
  → A: The new access-posture diagnostic (`GET /api/v1/access`) is the support export: it
  reports configuration state (mode, which restrictions are active or ignored, key status,
  counts) and never a secret value. Logs additionally pass through a redaction processor that
  replaces any configured secret value and any decrypted credential with `[redacted]`.
- Q: Can packaged-stack acceptance run in this environment?
  → A: No (no container runtime). The acceptance suite is specified as a runnable script under
  `deploy/acceptance/`, its scenarios are mirrored hermetically under TestClient, and the
  packaged evidence stays an unverified ledger gap for the owner to execute.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Refuse an unsafe or ambiguous start (Priority: P1)

An operator starts Hangar. If the access mode is unset, ambiguous between the canonical and
legacy selectors, or a protected mode is incomplete (no identity restriction, no proxy trust,
no dedicated session secret, unreadable CA bundle, unusable encryption key, unacknowledged
public bind), Hangar refuses to start and the error names every variable to fix.

**Why this priority**: every other protection is moot if Hangar starts in an unsafe shape.

**Independent Test**: call the startup gate with each configuration in a table and assert
refuse/start plus the named variables.

**Acceptance Scenarios**:

1. **Given** no access mode, **When** Hangar starts, **Then** it refuses and the message names
   `HANGAR_ACCESS_MODE` and its three values (and the legacy selector).
2. **Given** `HANGAR_ACCESS_MODE=disabled` and `HANGAR_FORWARD_AUTH=enabled`, **When** it
   starts, **Then** it refuses as ambiguous, naming both.
3. **Given** `forward-auth` with no allowed user, or no CIDR and no secret, **When** it starts,
   **Then** it refuses naming the missing variable.
4. **Given** `oidc` without allowlist or without a dedicated session secret, **Then** it refuses.
5. **Given** `disabled` on a loopback bind, **Then** it starts with a warning and the UI shows
   an evaluation banner.

---

### User Story 2 - Only the intended operator enters (Priority: P1)

In forward-auth and OIDC modes, the configured identity succeeds, a second authenticated
identity is denied, a forged identity header from an untrusted peer is denied, protected
changes require an authorized session, and the identity that made a change is the actor in
its audit record. OIDC sessions expire and end at logout, and an identity removed from the
allowlist is refused on its next request.

**Why this priority**: it is the security promise the README makes (SC-007).

**Independent Test**: TestClient against each mode with the intended identity, a second
identity, no identity, and a forged header.

**Acceptance Scenarios**:

1. **Given** forward-auth with allowed user `alice` and a proxy secret, **When** the proxy sends
   `alice`, **Then** reads and protected changes succeed and audit rows carry `alice`.
2. **When** the proxy sends `bob`, **Then** 403. **When** a direct peer sends `alice` without the
   proxy proof, **Then** 403.
3. **Given** OIDC with allowlist `alice@x`, **When** `bob@x` completes login, **Then** 403 and
   no session; **When** a session's expiry passes or it has no expiry, **Then** 401.
4. **When** a protected change (`POST/PUT/DELETE`) arrives with no authorized session,
   **Then** it is refused and nothing is written.

---

### User Story 3 - Credentials are stored only under a usable key, and live is never demo (Priority: P1)

An operator adds a live connection. Without a usable encryption key the request is refused
before anything is stored. A connection without a credential is refused (#205). Seeded demo
fixtures remain demo-only, are labeled as demo, and can never hold a live credential.

**Why this priority**: #205 is a beta-gating contradiction; storing secrets under no key is
an at-rest leak.

**Independent Test**: POST connections with/without credential and with/without key; inspect
the database bytes for plaintext; seed demo data and confirm it still renders, labeled.

**Acceptance Scenarios**:

1. **Given** no `HANGAR_SECRET_KEY`, **When** a credential is posted, **Then** 409 naming the
   variable and nothing is stored.
2. **Given** a read-only connection with no credential, **When** posted, **Then** 400 (#205).
3. **Given** seeded demo data, **Then** demo connections are served by the simulator, carry
   `demo: true`, and a credential cannot be attached to them.
4. **Given** a live connection whose ciphertext was written under another key, **Then** its
   status is `unreadable`, sync and remediation refuse with a safe message, and no fallback
   to the simulator or anonymous call occurs.

---

### User Story 4 - Replace and revoke secrets safely (Priority: P2)

The operator rotates the encryption key, replaces a connection's credential or webhook
secret, clears a per-connection webhook secret, and rotates the session secret, without
losing data and without secrets appearing in responses or logs.

**Independent Test**: rotate with `HANGAR_SECRET_KEY_PREVIOUS` and assert every ciphertext
column decrypts under the new key alone; replace and clear through the API.

**Acceptance Scenarios**:

1. **Given** credentials stored under key A, **When** Hangar starts with key B and previous key
   A, **Then** all stored secrets are re-encrypted under B and decrypt without A afterwards.
2. **When** the operator replaces a connection's credential, **Then** the new one is used and
   the response carries no secret.
3. **Given** an unreadable per-connection webhook secret, **When** a delivery arrives, **Then**
   it is refused (503) and the global secret is not used.

---

### User Story 5 - See what is protected before connecting (Priority: P2)

Before connecting a provider, the operator sees the access posture: mode, whether this is an
evaluation instance, which restrictions are active, which configured restrictions are
**ignored** by the current mode, proxy-trust and TLS state, and encryption-key status. The
same document is the support export and contains no secret.

**Independent Test**: GET the posture with restrictions set for another mode and assert they
are listed as ignored; render the Add-connection dialog and the shell banner.

**Acceptance Scenarios**:

1. **Given** `disabled` with `HANGAR_FORWARD_AUTH_ALLOWED_USER` set, **Then** the posture lists
   it as ignored and the Add-connection dialog shows it before submit.
2. **Given** no encryption key, **Then** the Add-connection dialog explains and disables submit.
3. **Given** any configuration, **Then** no configured secret value appears in the posture.

---

### User Story 6 - Documented settings reach the container (Priority: P2)

Every setting the application reads is documented in `deploy/.env.example`, and every
documented setting reaches the Hangar service in both Compose files.

**Independent Test**: a hermetic test derives the variable set from `Settings` and checks the
docs and both Compose files.

**Acceptance Scenarios**:

1. **Given** a setting in `Settings`, **Then** it is documented in `.env.example` and in the
   CONTRIBUTING configuration table.
2. **Given** a documented setting in `.env`, **Then** both Compose files deliver it to the
   Hangar container.

### Edge Cases

- Legacy selector set to an unknown value (`HANGAR_FORWARD_AUTH=yes`) → refuse, naming it.
- `HANGAR_ACCESS_MODE=` (empty) with a legacy value → legacy wins with deprecation warning.
- `HANGAR_SECRET_KEY_PREVIOUS` set but no current key → refuse (nothing to rotate to).
- Rotation finds a ciphertext neither key decrypts → leave it, count it as unreadable, warn.
- A webhook arrives for a demo connection → handled as today (secret lookup); demo rows carry no
  per-connection secret.
- OIDC `HANGAR_OIDC_REDIRECT_URL` with `http://` while secure cookies are on → refuse.
- A session cookie minted before this change (no `exp`) → 401.

## Requirements *(mandatory)*

### Functional Requirements

**Boundary and selector**

- **FR-001**: Hangar MUST resolve the access mode from `HANGAR_ACCESS_MODE` first and the
  legacy `HANGAR_FORWARD_AUTH` only when the canonical selector is unset or empty.
- **FR-002**: Hangar MUST refuse to start when both selectors are set and disagree, when the
  legacy selector has an unrecognized value, or when neither is set; the message MUST name
  `HANGAR_ACCESS_MODE` and its values.
- **FR-003**: When both selectors agree, Hangar MUST start and warn that the legacy selector
  is deprecated.
- **FR-004**: `disabled` mode MUST start on a loopback bind with a startup warning; on any
  other bind it MUST also require `HANGAR_ALLOW_PUBLIC_BIND=true`. The SPA MUST show a
  persistent evaluation banner whenever the mode is `disabled`.
- **FR-005**: The bind gate MUST evaluate the address the server actually binds: Hangar MUST
  provide a launcher that binds `HANGAR_HOST:HANGAR_PORT`, and the image MUST use it.

**Protected modes**

- **FR-006**: `forward-auth` MUST refuse to start without `HANGAR_FORWARD_AUTH_ALLOWED_USER`,
  without any proxy trust (`HANGAR_TRUSTED_PROXY_CIDR` or `HANGAR_TRUSTED_PROXY_SECRET`),
  with an all-addresses CIDR, or with a proxy secret shorter than 32 characters.
- **FR-007**: `forward-auth` MUST warn when the only proxy trust is a CIDR broader than /24
  (IPv4) or /64 (IPv6).
- **FR-008**: `oidc` MUST refuse to start without issuer, client id, client secret, an
  allowlist (users or groups), and a dedicated `HANGAR_SESSION_SECRET` of ≥32 characters
  different from `HANGAR_SECRET_KEY`; with an unreadable CA bundle; or with an `http://`
  redirect URL while secure cookies are on.
- **FR-009**: An OIDC session MUST be refused (401) when it has no expiry, is past expiry, or
  its stored identity no longer passes the current allowlist; logout MUST clear it.
- **FR-010**: The resolved identity (forward-auth header value or OIDC username claim) MUST be
  the actor on every audit record written during that request.
- **FR-011**: A request without an authorized identity MUST NOT reach any state-changing
  endpoint.

**Visibility**

- **FR-012**: Hangar MUST expose `GET /api/v1/access` (behind the access middleware) returning
  the access posture: mode, selector source, evaluation flag, bind host and public-bind
  acknowledgement, active identity restriction (identity names, no secrets), proxy trust
  (CIDRs, whether a secret is configured), OIDC TLS state, session settings, encryption-key
  status, stored-credential counts by status, ignored settings, and warnings.
- **FR-013**: A configured restriction that the active mode does not enforce MUST appear in
  the posture's `ignored` list and as a startup warning.
- **FR-014**: The Add-connection dialog MUST show posture warnings and ignored restrictions
  before submit, and MUST disable submit when the encryption key is missing.

**Credentials**

- **FR-015**: Storing any secret (connection credential, webhook secret, App registration
  secret) MUST be refused with 409 and a message naming `HANGAR_SECRET_KEY` when no usable
  key is configured; nothing is stored.
- **FR-016**: A set `HANGAR_SECRET_KEY` that is neither a Fernet key nor ≥32 characters MUST
  refuse startup; a ≥32-character non-Fernet secret MUST start with a `derived` warning.
- **FR-017**: `HANGAR_SECRET_KEY_PREVIOUS` MUST be accepted for decryption only; at startup
  every stored ciphertext readable by the previous key MUST be re-encrypted under the
  current key. Only counts are logged.
- **FR-018**: A live connection MUST NOT be created without a credential (#205). The demo
  simulator MUST serve only demo fixtures; a live connection with a missing or unreadable
  credential MUST fail closed with a named `credential_status`.
- **FR-019**: Demo fixtures MUST be marked as such, labeled in the API (`demo: true`) and UI,
  and MUST NOT accept a credential.
- **FR-020**: The operator MUST be able to replace a live connection's credential and replace
  or clear its webhook secret (`PUT /api/v1/providers/{id}/credential`); responses MUST NOT
  contain secrets.
- **FR-021**: An unreadable per-connection webhook secret MUST refuse the delivery (503)
  without falling back to the global secret.
- **FR-022**: Undecryptable ciphertext MUST surface as a safe 409 on remediation/repo listing
  and a safe log event (connection id only) on sync, never as a 500 or a stack trace.

**Diagnostics and configuration**

- **FR-023**: No configured secret (encryption keys, session secret, proxy secret, OIDC client
  secret, webhook secret, Postgres password) or decrypted credential may appear in any API
  response, the posture export, or logs; logs MUST pass through a redaction processor.
- **FR-024**: Every `Settings` field MUST be documented in `deploy/.env.example` and the
  CONTRIBUTING configuration table, and both Compose files MUST deliver every documented
  setting to the Hangar service; a hermetic test MUST enforce this.
- **FR-025**: A packaged-stack acceptance script MUST exist under `deploy/acceptance/` covering:
  refused start without mode and without trust, intended identity succeeds, second identity
  denied, forged header denied, protected change requires an authorized identity, no secret
  in responses/logs/posture, and no plaintext credential in the database file. Its scenarios
  MUST also run hermetically in the test suite.

### Key Entities

- **Access posture**: a derived, secret-free description of the current access configuration.
- **Connection kind**: `demo` (seeded fixture, simulator-served, no credential) or `live`
  (must carry a credential).
- **Credential status**: `demo` | `ok` | `missing` | `unreadable` per connection.
- **Key status**: `missing` | `fernet` | `derived` | `unusable`, plus whether a previous key is set.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of the ambiguous/incomplete configurations in the startup table refuse to
  start, each naming the variable to fix.
- **SC-002**: In each protected mode, the intended identity succeeds and a second identity, a
  forged header, and an anonymous request are each denied (0 false admits in the suite).
- **SC-003**: 0 configured secret values appear across all API responses, the posture export,
  and captured logs in the secret-scan test.
- **SC-004**: 0 credential-less live connections can be created; demo fixtures render
  unchanged and labeled.
- **SC-005**: After a key rotation, 100% of stored ciphertext decrypts under the new key alone.
- **SC-006**: Every setting `Settings` reads is documented and delivered by both Compose files.
- **SC-007**: The packaged acceptance script exists and is runnable by the owner; its
  hermetic mirror passes in CI.

## Assumptions

- Single operator: one identity (or one IdP group) is the intended audience.
- Forward-auth logout and expiry are owned by the proxy/IdP; Hangar documents this.
- Upstream credential revocation at the provider is observed as sync failure and staleness
  (existing behavior), not a new status.
- No container runtime or real IdP is available here; packaged and real-IdP evidence stays
  unverified in the release ledger.
