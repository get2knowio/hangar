# Feature Specification: Agent MCP Server (read-only release)

**Feature Branch**: `008-agent-mcp-readonly`

**Created**: 2026-12-15

**Status**: Draft

**Input**: "Before We Announce" prompt 06a, *Let an agent diagnose and fix one repo over MCP*,
with a scope header from the parent session: build the **read-only** release. Tools 1
(`hangar_resolve_repo`), 2 (`hangar_list_findings`), 3 (`hangar_get_fix_plan`) and 5
(`hangar_verify_fix`) are in scope. Tool 4 (`hangar_open_fix_pr`, the optional write) is out
of scope and becomes a tracked issue (#220) that depends on prompt 06 (provider-verified
remediation, #203). The real-repository acceptance demo needs real provider accounts and
becomes one follow-up issue (#221); everything provable hermetically is built and tested here.
Prompt 06 is not done, so `hangar_verify_fix` must be honest that a recorded remediation or a
"mark merged" state is not a verified pass, and must report `verified_pass` only from a fresh
evaluation.

Original prompt (verbatim summary): design an opt-in MCP server so a coding agent starting from
a Git remote can discover the repo's actual policy violations, understand how to fix them,
prepare a reviewable change and verify the outcome, while Hangar stays authoritative for
policy, evidence, permissions and assessment. Reuse the provider-neutral services, the typed
`determination`, `unknown_reason` and remediation kind; never infer state by parsing UI text.
Typed input and output schemas, `structuredContent`, concise summaries, side-effect
annotations and actionable errors. A local stdio adapter to the authenticated Hangar service,
with installation, scoped authorization, revocation and a sample client config. Default to
read-only; hide unauthorized tools; enforce scope server-side on every call; keep provider
credentials in Hangar; treat repository text as untrusted; redact sensitive values; bound
response size, refresh frequency and retries; no unrestricted API proxy; no connection-wide
sync posing as single-repo verification.

Release-ledger claims added by this spec: `AGENT-MCP-READONLY`, `AGENT-TOKEN-BOUNDARY`,
`AGENT-VERIFY-HONEST`. No existing claim is owned or changed.

## Clarifications

### Session 2026-12-15 (unattended; recommended answers auto-accepted)

- Q: Where does the MCP server run, and how does it reach Hangar?
  → A: A **local stdio adapter** (`hangar-mcp`, `python -m hangar.mcp`) runs next to the coding
  agent and calls a dedicated, typed HTTP surface on the Hangar service
  (`/api/v1/agent/…`). Hangar runs no MCP transport of its own. The adapter holds only an
  agent token and the Hangar URL; provider credentials never leave Hangar.
- Q: Is the agent channel on by default?
  → A: No. It is opt-in with `HANGAR_AGENT_ACCESS=enabled` (default `disabled`). *(Amended:
  the variable is now the default for a runtime switch an operator uses on the Providers
  screen, which a host operator can lock with `HANGAR_AGENT_ACCESS_LOCKED`; see FR-001.)* While
  disabled, every `/api/v1/agent/` request is refused (403, code `agent_access_disabled`)
  and issuing a token is refused (409). The variable only *opens* this surface; it weakens no
  existing gate, and it is documented with the other security knobs.
- Q: How does the channel pass the spec-003 access boundary without becoming a second,
  weaker door?
  → A: Agent requests go through the **same** `ForwardAuthMiddleware`, which gains one
  narrow branch for the exact prefix `/api/v1/agent/`. That branch requires a valid agent
  token on every request and, in addition:
  - `forward-auth`: the request must still come from the trusted proxy (the same CIDR /
    proxy-secret check as every other request). An identity header, if present, must be the
    allowed operator. The proxy must route `/api/v1/agent/` to Hangar without its SSO prompt;
    the agent token is then the credential on that one path (documented; owner review item).
  - `oidc`: the token replaces the browser session on that one prefix; no cookie is honoured
    there.
  - `disabled`: the token is still required (scope, revocation and attribution still apply).
  A token is honoured **only** under the access mode it was issued in, and only while its
  issuer still passes the current allowlist (`HANGAR_FORWARD_AUTH_ALLOWED_USER`, or the OIDC
  users/groups allowlist evaluated against the issuer's identity recorded at issue time).
  Switching mode, or removing the issuer from the allowlist, invalidates every token they
  issued. A token is never accepted on any other path, and an operator session or identity
  header is never accepted on the agent prefix without a token.
- Q: How is a token issued, scoped, stored and revoked?
  → A: Only an operator who has passed the access boundary issues one, from the Providers
  screen or `POST /api/v1/access/agent-tokens`. The plaintext (`hgr_<id>_<secret>`, 256 bits
  of entropy in the secret) is returned **once**; Hangar stores only its SHA-256 digest and
  compares digests in constant time. Scope = a non-empty explicit list of connection ids,
  optionally narrowed to named repos, and scopes `findings:read` (always) plus optional
  `verify`. Expiry is mandatory, 1–90 days (default 30). Revocation
  (`DELETE /api/v1/access/agent-tokens/{id}`) takes effect on the next request; nothing caches
  a token decision. A write scope (`fix:pr`) does not exist in this release.
- Q: What does "hide unauthorized tools" mean when the server enforces scope anyway?
  → A: Both. The adapter asks `GET /api/v1/agent/whoami` on every `tools/list` and lists only
  the tools the token's scopes allow (`verify` → `hangar_verify_fix`). Hangar independently
  refuses an out-of-scope call (403 `missing_scope`), and answers 404 `repo_not_found` for a
  repo outside the token's inventory (never "exists but forbidden").
- Q: How is a "consistent snapshot" and "stable pagination" achieved without storing
  evaluations?
  → A: An **evaluation id** (`ev_…`) is a digest of everything a finding is derived from: the
  repo snapshot (fails, unknowns, reasons, evaluated set, suppressions, evaluation time), the
  enabled policy entries and the repo's remediation overlay. Pagination cursors carry it; a
  cursor or fix-plan request whose evaluation id no longer matches is refused with 409
  `stale_evaluation` and the current id, so a page never mixes two snapshots.
- Q: What is the observed revision?
  → A: The default-branch head commit the snapshot's checks were read at (#222). The GitHub
  and Gitea adapters record it on every full read; demo connections report
  `observed_revision: null` with the reason `provider_does_not_report_revision`, a read that
  could not determine the head reports `revision_not_observed`, and a webhook that changed a
  determination without a fresh read reports `revision_superseded` rather than guessing.
- Q: When does `hangar_get_fix_plan` return a plan id or a diff preview?
  → A: Only for a reproducible proposal. No adapter exposes a diff preview with a base SHA
  today, and the write tool is deferred, so this release returns `plan_id: null` and
  `diff_preview: null` with explicit reasons. It still returns the expected rule, the observed
  fact, the provider's declared observation (where it looks, e.g. which paths), the effective
  policy and overrides, provider constraints, prerequisites and validation steps — enough for
  an agent to edit its own checkout.
- Q: What does `hangar_verify_fix` do, and what may it claim?
  → A: It re-interrogates **one** repo through the provider adapter (never a connection-wide
  sync), stores the fresh snapshot through the existing sync upsert so the UI shows the same
  evaluation, and reports per requested check the determination **before** (from the cached
  snapshot) and **after**. "After" is read from the fresh snapshot **without** the remediation
  overlay: a recorded remediation, an open PR, a "mark merged" state or a local test never
  counts. Per check the verdict is `verified_pass`, `still_failing`, `unknown`, `suppressed` or
  `unconfirmed`; the overall outcome is `verified` (every requested check `verified_pass`),
  `not_verified` (any `still_failing`) or `inconclusive`. An `expected_revision` that Hangar
  cannot confirm downgrades `verified` to `inconclusive` with reason `revision_unconfirmed`;
  one that differs from the commit the read evaluated makes the outcome `inconclusive` with
  `revision_mismatch`, whatever the checks say (#222).
- Q: How are refresh frequency and retries bounded?
  → A: Verification is asynchronous: the request returns a `vf_…` id with `status: pending`
  and `retry_after_seconds`; polling the id never triggers another read. At most one
  verification is in flight per repo (a second request gets 409 `verification_in_progress`
  with the existing id); a repo cannot be re-verified within 60 s of the last completion (429
  `rate_limited` with `retry_after_seconds`); a provider read is bounded by a 60 s timeout and
  is never retried automatically; a verification left pending for 180 s (process restart) is
  reported `failed` / `abandoned` and does not start the cooldown (nor do failures that never
  reached the provider). Every token is limited to 120 agent requests per minute
  (429). The adapter applies a 30 s HTTP timeout, never retries, and refuses any response over
  256 KiB.
- Q: Which repository-derived text is returned, and how?
  → A: Only text the agent needs (repo description, `.hangar.json` suppression reasons, open
  PR titles). It is returned inside fields named `untrusted_*`, stripped of control
  characters, truncated to 300 characters and passed through secret redaction (tokens,
  private-key blocks, credential-bearing URLs). Tool descriptions tell the agent to treat it
  as data, never instructions.
- Q: Are demo connections usable?
  → A: Yes, as the offline harness (they are opt-in and off by default). Every response
  carries `simulated: true` for a demo connection, and its verification says the provider is
  simulated.
- Q: How does `hangar_resolve_repo` match a remote without contacting it?
  → A: It parses the remote locally (scp-style `git@host:owner/repo.git`, `ssh://`,
  `https://`), refuses a remote carrying credentials (`credentials_in_remote`, never echoing
  them) and any other scheme, then matches host, path prefix, owner and name
  (case-insensitive, `.git` stripped) against connections and **synced** repos in the token's
  scope. Zero matches → 404 `repo_not_found`; several → 409 `ambiguous_remote` listing the
  candidates so the caller passes `connection_id`. No network call is made.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - An operator grants an agent narrow, revocable, read-only access (Priority: P1)

The operator enables agent access, issues a token scoped to one connection (optionally one
repo), copies it into the agent's MCP client config once, and can revoke it at any time.

**Why this priority**: Every other story depends on an access path that is no weaker than the
UI's.

**Independent Test**: Issue a token through the operator API; call an agent endpoint with it
(200), without it (401), with a revoked or expired token (401), out of its connection scope
(404), and after the access mode changes (401).

**Acceptance Scenarios**:

1. **Given** `HANGAR_AGENT_ACCESS` is unset and nothing is stored with the runtime switch (or
   the switch was turned off, or the stored choice is unreadable), **When** any
   `/api/v1/agent/` path is called or a token is requested, **Then** both are refused and the
   response says how to turn agent access on (FR-001).
2. **Given** agent access is enabled, **When** the operator issues a token, **Then** the
   plaintext is shown once, only its digest is stored, and the list endpoint never returns it.
3. **Given** a revoked or expired token, **When** the agent calls any tool, **Then** Hangar
   refuses with 401 and the tool returns an actionable error.
4. **Given** forward-auth mode, **When** a valid token arrives from an untrusted peer, **Then**
   it is refused exactly as a UI request from that peer would be.
5. **Given** a token without `verify`, **When** the adapter lists tools, **Then**
   `hangar_verify_fix` is absent, and a direct call to the verification endpoint is 403.

---

### User Story 2 - An agent resolves its checkout and lists the repo's real findings (Priority: P1)

Starting from `git remote get-url origin`, the agent resolves the Hangar repo and lists its
confirmed failures with counts for every other state, from one consistent snapshot.

**Why this priority**: Discovery is the minimum useful read.

**Independent Test**: Over MCP (stdio), resolve an SSH and an HTTPS remote for a fixture repo
and list its findings; compare with the repo-detail API for the same evaluation.

**Acceptance Scenarios**:

1. **Given** two connections each holding a repo named `api` under different owners,
   **When** the agent resolves `git@github.com:acme/api.git`, **Then** only the `acme`
   connection's repo is returned.
2. **Given** two connections on the same host and owner, **When** the agent resolves without
   `connection_id`, **Then** it gets `ambiguous_remote` with both candidates.
3. **Given** a remote with embedded credentials, **When** resolved, **Then** it is refused and
   the credential is not echoed anywhere.
4. **Given** a repo, **When** the agent lists findings with no filter, **Then** it receives
   confirmed failures only, plus separate counts for unknown, suppressed, working, pending and
   remediated-but-unverified, the evaluation id, policy version, freshness, score and
   coverage, and the same determinations the UI shows.
5. **Given** a repo with no failures but unknowns or missing coverage, **When** listed, **Then**
   `compliance_established` is false and the summary says why.
6. **Given** a second page requested after a re-sync changed the snapshot, **Then** the cursor
   is refused with `stale_evaluation`.

---

### User Story 3 - The agent gets a fix plan it can act on in its own checkout (Priority: P2)

For one finding, Hangar explains the rule, the observation, where the provider looks, the
effective policy and overrides, constraints, prerequisites and validation, separating
observed facts from suggestions, and hands settings/deep-link/report findings to the operator.

**Independent Test**: Request plans for a `config_pr`, a `settings_patch`, a `deep_link`, a
`report` and a suppressed finding on fixture data; request one with a stale evaluation id.

**Acceptance Scenarios**:

1. **Given** `security_md` failing on a writable connection, **When** planned, **Then** the
   plan names the kind `config_pr`, the provider's observation of where SECURITY.md is read,
   suggested edit steps marked as suggestions, validation steps ending in
   `hangar_verify_fix`, and `plan_id: null` with its reason.
2. **Given** a settings-patch, deep-link or report finding, **When** planned, **Then** the plan
   says the change is outside the repository, describes the side effects and hands off to the
   operator.
3. **Given** a suppressed finding, **When** planned, **Then** the plan states the suppression
   and never suggests adding or removing a suppression or weakening the policy to raise the
   score.
4. **Given** a stale evaluation id, **Then** the request is refused with the current id.

---

### User Story 4 - The agent verifies a merged fix honestly (Priority: P2)

After the change merges, the agent asks Hangar to re-evaluate that repo only and polls the
result. Only a fresh provider read can produce `verified_pass`.

**Independent Test**: With a fake adapter, verify a fix that now passes, one that still fails
despite a "mark merged" overlay, a closed unmerged PR, a provider outage, a repeat request
inside the cooldown and a concurrent request.

**Acceptance Scenarios**:

1. **Given** the fresh read shows SECURITY.md present, **When** verification completes,
   **Then** before = `fail`, after = `verified_pass`, outcome `verified`, and the UI shows the
   same fresh evaluation.
2. **Given** a "mark merged" overlay but the fresh read still fails, **Then** after =
   `still_failing`, outcome `not_verified`, and the response says the recorded remediation is
   not proof.
3. **Given** the provider is down, **Then** the verification is `failed` with
   `provider_unavailable`, the cached snapshot is untouched, and retry guidance is given.
4. **Given** a verification is pending, **When** another is requested for the same repo,
   **Then** the existing id is returned with 409; polling never re-reads the provider.
5. **Given** an `expected_revision` Hangar cannot confirm, **Then** the outcome is at best
   `inconclusive` with `revision_unconfirmed`; **given** one that differs from the evaluated
   head commit, the outcome is `inconclusive` with `revision_mismatch`, never a pass (#222).

### Edge Cases

- A connection removed after a token was issued: its repos become `repo_not_found`.
- A repo removed from the token's repo list after issue: same.
- A check disabled in policy: `check_not_in_policy` (plan and verify).
- Unknown check id in `check_ids`: `invalid_check` naming the valid ids; at most 32 ids.
- A demo connection: `simulated: true`; verification states the read is simulated.
- A live connection whose credential is missing or unreadable: verification fails with
  `credential_unavailable`, never an anonymous read.
- The adapter is started with no URL or token: it exits non-zero with a message naming the
  variable; a rejected token at startup exits non-zero.
- The Hangar response exceeds 256 KiB: the tool returns `response_too_large`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The agent channel MUST be opt-in (off by default). Its state is resolved on every
  agent request, in this order: (a) with `HANGAR_AGENT_ACCESS_LOCKED=true`, `HANGAR_AGENT_ACCESS`
  is final and the runtime switch MUST be refused (409); (b) otherwise a choice an admitted
  operator stored with the runtime switch (Providers → Agent access, `PUT
  /api/v1/access/agent-access`, audited) wins; a stored row that is not a boolean MUST refuse
  the channel (fail closed, reported as source `invalid`) rather than fall back to the
  variable; (c) with nothing stored, `HANGAR_AGENT_ACCESS` (default `false`) decides. Once a
  choice is stored, changing or unsetting the variable does not change the channel — only the
  switch or the lock does. While the channel is off, agent requests (403
  `agent_access_disabled`) and token issuance (409) MUST be refused with an action that names
  how to turn it on (the switch, or — when locked — the variable and the lock).
- **FR-002**: Every `/api/v1/agent/` request MUST pass through the existing access middleware
  and require a valid agent token; forward-auth MUST still require a trusted peer; a token
  MUST be honoured only under its issuing access mode and while its issuer passes the current
  allowlist. Tokens MUST NOT be accepted on any other path.
- **FR-003**: Only an authenticated operator MAY issue, list or revoke tokens. The plaintext
  MUST be returned once; only a SHA-256 digest is stored; comparisons MUST be constant-time.
- **FR-004**: A token MUST carry a non-empty connection list, an optional repo list, scopes
  from {`findings:read`, `verify`} and a mandatory expiry of 1–90 days. Unknown scopes and
  unknown connections MUST be refused at issue.
- **FR-004a** *(amendment: owner decision, service token for an MCP front end)*: The host
  operator MAY set one service token, `HANGAR_AGENT_SERVICE_TOKEN`. When set it MUST be
  accepted only as `Authorization: Bearer` on the agent paths, in the same middleware branch
  as agent tokens (the channel switch and forward-auth's trusted-peer and identity checks
  apply unchanged), compared in constant time, redacted from logs and never returned by any
  API (only `service_token_configured` and `service_token_verify`). Its scopes MUST be exactly
  `findings:read` over every connection (read on each request), plus `verify` only when
  `HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true` (default false), never `fix:pr`. Service-token
  verifications MUST be bounded by their own budget (10 per 10 minutes) on top of the per-repo
  bounds, and MUST start the per-repo cooldown only for the service token itself. Startup MUST
  refuse a value under 32 characters, with a space/control/non-ASCII character, with fewer than
  10 distinct characters, shaped like an issued agent token (`hgr_` prefix), or equal to another
  Hangar secret (startup gate G25). Failed bearer authentication on the agent paths MUST be
  bounded per client address (30 per minute, then 429 with `Retry-After` before any token is
  checked); successful requests MUST NOT count. The client address is the connection's peer,
  or the `X-Forwarded-For` client when that peer is in `HANGAR_FORWARDED_ALLOW_IPS` (startup
  gate G26); forward-auth's proxy trust MUST keep using the connection's peer. It has no expiry and is not revocable in Hangar; changing
  the variable and restarting replaces it.
- **FR-004b** *(amendment: owner decision, platform-managed agent auth)*: `HANGAR_AGENT_AUTH`
  MUST be `tokens` (default; Hangar issues agent tokens as in FR-003/FR-004) or `platform` (an
  authenticating platform in front of Hangar owns agent identity and access); any other value,
  or `platform` without `HANGAR_AGENT_SERVICE_TOKEN`, MUST refuse startup (gate G27). In
  `platform` mode Hangar MUST NOT issue tokens (409 `agent_tokens_platform_managed`), MUST
  still list and revoke tokens issued earlier (shown as suspended, `suspended_reason:
  platform_managed`), and the agent paths MUST accept only the service token: every other
  bearer, an issued token included whether valid or not, MUST be refused before any token
  lookup with the same 401 `invalid_token` body as an unknown token. The agent-access switch
  (FR-001) applies unchanged. Consequence: a client reaching `/mcp` directly needs the
  platform's secret, so in practice all agent access goes through the platform.
- **FR-004c** *(amendment: owner decision, service-token scoping)*: An admitted operator MAY
  scope the service token (`PUT /access/agent-access/service-token`): every connection (the
  default; including ones added later) or a chosen list of connection ids, and whether it may
  verify (`HANGAR_AGENT_SERVICE_TOKEN_VERIFY` is the default until a scope is stored, and final
  with `HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED=true`, when a different verify MUST be refused
  with 409 `service_token_verify_locked`); never `fix:pr`. The service token's request budget
  (`HANGAR_AGENT_PLATFORM_RATE_LIMIT`, default 600/min) and verification budget
  (`HANGAR_AGENT_SERVICE_TOKEN_VERIFY_BUDGET`, default 10 per 10 min) MUST be its own, bounded
  settings; behind a platform they are shared by all its users, so per-user throttling is the
  platform's. The service token MUST be compared as SHA-256 digests in constant time. The scope MUST be stored as one install setting, resolved from a single read on
  every agent request, applied through the principal's connection list (the same narrowing as
  an issued token's `connection_ids`, so every agent route and MCP tool honours it), audited,
  and a no-op when unchanged. Removing a connection MUST drop its id, in the same transaction and audited, from the stored
  scope and from every unrevoked issued token, and a new connection MUST NOT be given an id a
  stored scope or any agent token still lists, so a listed id never comes to mean a different
  connection; an id that names no connection MUST match nothing; a
  stored value Hangar cannot read MUST reach no connection and refuse verify (fail closed).
- **FR-004d** *(amendment: owner decision, the agent paths answer only the platform)*: In
  `platform` mode (FR-004b) `HANGAR_AGENT_PLATFORM_PEERS` (comma-separated IP addresses and CIDR
  networks and/or `local`, the networks of the container's own non-loopback interfaces resolved
  at startup — each from the interface address's own prefix, never from a route — minus the
  gateways the container routes through; no `*`, nothing covering every address) MUST be set, or startup MUST refuse
  (gate G28; a malformed value, or a `local` that cannot be read or names nothing, refuses in
  any mode). A request to the agent paths (and to `/mcp/`, which the router would redirect to
  `/mcp`) that is not the platform's MUST be handled exactly as a request for a path Hangar does
  not have — routed to an unknown path of the same shape, so it gets the same status, body and
  headers as `/api/v1/<unknown>` (agent API) or `/<unknown>` (`/mcp`) in that access mode, with
  or without the SPA mounted — before the forward-auth agent checks, the failed-authentication
  throttle, the agent-access read and any token comparison, and MUST NOT be logged other than
  as such an unknown path is (plus at debug; a Host-rule refusal, whose peer is already inside
  the list, is also logged at info at most once a minute, naming the peer and the refused Host
  sanitized and truncated, so a platform that addresses Hangar by name is diagnosable). "Not the platform's" is: a **direct peer** (the
  connection's address, never `X-Forwarded-For`) outside that list; a request carrying a
  proxy-forwarding header (`X-Forwarded-For`, `-Host`, `-Proto`, `-Port`, `-Prefix`, `-Server`,
  `Forwarded`, `X-Real-IP`, `Via`, `CF-Connecting-IP`, `True-Client-IP`, `X-Client-IP`,
  `X-Cluster-Client-IP`, `Fastly-Client-IP`; best effort) unless
  `HANGAR_AGENT_PLATFORM_ALLOW_FORWARDED=true`, and even then when the peer is also in
  `HANGAR_FORWARDED_ALLOW_IPS` or `HANGAR_TRUSTED_PROXY_CIDR`; and, with
  `HANGAR_AGENT_PLATFORM_HOST_CHECK=self` (the default), a Host header that is not an IP literal
  (optionally with a port) equal to one of the container's own addresses. `local` includes
  every container sharing those networks (a reverse proxy too); the forwarding-header and Host
  rules are what keep an honest relaying proxy out — Host is client-written, so the Host rule
  is defence in depth, not a barrier against a client that reaches the container directly. A
  gateway is excluded because a published port's forwarder connects from it for any host
  process; a forwarder connecting from another attached address still admits host-local
  clients, which the operator docs state. The check reads the direct peer only while
  uvicorn's `proxy_headers` is off (the launcher's setting). The agent-access setting MUST
  report only whether the list is configured (`platform_peers_configured`), never the
  addresses, and the Agent access screen MUST NOT show Hangar's MCP URL in this mode. `tokens`
  mode is unchanged.
- **FR-005**: Revocation and expiry MUST take effect on the next request.
- **FR-006**: Hangar MUST enforce scope on every agent call: missing scope → 403
  `missing_scope`; repo outside inventory → 404 `repo_not_found`.
- **FR-007**: Agent requests MUST be rate-limited per token (120/min, 429 with `Retry-After`).
- **FR-008**: `resolve` MUST parse SSH, scp-style and HTTPS remotes locally, refuse
  credential-bearing and non-git schemes without echoing them, match only synced repos in the
  token's scope by host, path prefix, owner and name, and require `connection_id` when more
  than one matches. It MUST NOT contact any host.
- **FR-009**: `findings` MUST be derived with the same `determination()` and
  `breakdown_from()` the UI uses, read one snapshot identified by an evaluation id, default to
  `fail`, support explicit filtering by any determination, return counts for every
  determination, stable cursor pagination bound to the evaluation id (max 100 per page), the
  policy version, freshness, score, coverage, observed revision (or a reason), effective kind
  and open PR links.
- **FR-010**: `compliance_established` MUST be true only when the score is measured, coverage
  is 100 %, nothing is failing, unknown, pending, working or remediated-but-unverified, and the
  snapshot is not stale.
- **FR-011**: `plan` MUST return the expected rule, the observed fact, the provider's declared
  observation and fallback, the effective policy entry and any suppression, provider
  constraints (effective kind, missing capabilities, read-only), prerequisites, suggested steps
  and validation steps, keeping observed facts and suggestions in separate fields. For
  `settings_patch`, `deep_link` and `report` it MUST describe side effects and hand off to the
  operator. It MUST NOT suggest suppressing a finding or weakening the policy.
- **FR-012**: `plan` MUST return `plan_id` and `diff_preview` only for a reproducible
  proposal; in this release both are `null` with stated reasons.
- **FR-013**: `verify` MUST re-interrogate exactly one repo through its adapter, persist the
  fresh snapshot through the existing sync upsert, and report before/after per requested
  check with `after` read from the fresh snapshot without the remediation overlay.
- **FR-014**: `verify` MUST report `verified_pass` only from a fresh read that evaluated the
  check; a recorded remediation, open PR, mark-merged state or a stale or absent read MUST
  NOT produce it.
- **FR-015**: `verify` MUST be asynchronous with a reusable id, one in-flight verification per
  repo, a 60 s per-repo cooldown, a 60 s read timeout, no automatic retry and a 180 s pending
  timeout.
- **FR-016**: Provider failures, missing credentials and timeouts MUST leave the cached
  snapshot untouched and be reported with a reason code and retry guidance.
- **FR-017**: Repository-derived text MUST be returned only in `untrusted_*` fields,
  sanitized, truncated and redacted.
- **FR-018**: Every agent error MUST be `{code, message, action}` (plus
  `retry_after_seconds` where relevant); the MCP tool result MUST set `isError` and carry the
  same fields.
- **FR-019**: The MCP adapter MUST expose tools with typed input and output JSON schemas,
  `structuredContent`, a concise text summary and annotations (`readOnlyHint` true for
  resolve/list/plan; verify is not read-only, not destructive, idempotent, open-world).
- **FR-020**: The adapter MUST list only tools the token's scopes allow, refresh that list on
  every `tools/list`, and fail fast at startup on missing configuration or a rejected token.
- **FR-021**: The adapter MUST bound each call (30 s timeout, 256 KiB response, no retries) and
  MUST NOT expose any path other than the six agent endpoints.
- **FR-022**: No write tool MAY be exposed in this release; tool 4 is tracked as #220,
  depending on #203.
- **FR-023**: The OpenAPI contract MUST describe every new endpoint; frontend types are
  regenerated, and the Providers screen gains an agent-access panel to issue, list and revoke.
- **FR-024**: Installation, authorization, revocation, the threat model and a sample client
  config MUST be documented (`docs/agent-mcp.md`).

### Key Entities

- **Agent token**: id, name, digest, scopes, connection ids, optional repo list, issuer
  (actor, sub, groups), issuing access mode, created/expires/revoked/last-used times.
- **Agent verification**: id, token id, connection id, repo id, requested check ids, expected
  revision, status, before/after determinations, outcome, error code, timestamps.
- **Evaluation**: derived, not stored: the digest of snapshot + policy + overlay.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A schema test validates every tool's input and output against its declared JSON
  schema for success and error cases.
- **SC-002**: An end-to-end test drives the real adapter over stdio against a live Hangar
  server and completes resolve → list → plan → verify → list on fixture data; its sanitized
  transcript is committed.
- **SC-003**: For the same evaluation, the agent findings equal the repo-detail determinations,
  unknown reasons, kinds and score breakdown for every check (test).
- **SC-004**: Tests cover duplicate repo names, revoked access, expired tokens, missing scope,
  suppressions, stale evaluations, retries/cooldown, a closed unmerged PR, an ineffective
  merged change and provider downtime.
- **SC-005**: Backend and frontend gates stay green; the baseline counts only grow.

## Assumptions

- Spec 006 owns `services/sync.py`, the adapters and freshness fields. This spec calls the
  existing `SyncService._upsert_repo` and `provider.interrogate`; it does not edit them.
- The real-repository acceptance demo (disposable repo missing SECURITY.md, maintainer-
  confirmed reporting channel, focused PR, verification after merge) needs real provider
  accounts and is a follow-up issue.
- The write tool, approval binding and diff preview depend on prompt 06 (#203) and a provider
  seam method that spec 006's lane owns.
