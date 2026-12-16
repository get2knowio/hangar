# Research — spec 012

**D1 — Principle II ("every correction explicitly initiated by the operator").** An agent PR is
initiated by an agent the operator explicitly delegated to, through an opt-in instance switch,
a token the operator issued for named repositories, and a PR a maintainer must still merge.
Nothing reaches the default branch without human review. This is the reading the issue asks the
owner to confirm ("Owner review of the approval binding before merge"); the PR body asks it
explicitly. Alternative rejected: a per-PR operator click-through queue (a second UI flow, and
the issue specifies agent-side opening).

**D2 — Stateless MAC binding vs stored plans.** A `plan_id` is `fp1.<b64 payload>.<b64 mac>`,
HMAC-SHA256 with a 32-byte key from `secrets` generated at import. No table write per plan, no
key management, unforgeable, dies on restart (TTL 15 min anyway). Rejected: deriving from
`HANGAR_SECRET_KEY` (couples the binding to credential-encryption keys and rotation); stored
plan rows (a write on every read).

**D3 — Revision binding.** The plan is issued only when the provider preview's
`base_revision` equals the snapshot's `observed_revision`; so the determination ("fails") and the
diff are about the same commit. A moved head returns `revision_moved` and advises
`hangar_verify_fix` to refresh. At open, spec 009 re-plans; the digest includes the revision, so
a moved head is `plan_changed`. Demo connections have no revision and are labelled simulated.

**D4 — Durable limits need connection scope.** The audit log stores the connection label, not
its id, and labels are not unique; counting from it would let same-named repos on two
connections share a budget (Principle I). A new `agent_fix_requests` table (empty at upgrade,
acceptable to the rehearsal) holds `(token_id, connection_id, repo_id, check_id, plan_hash,
status, …)`.

**D5 — Idempotency.** Replay by `(token_id, plan_hash)` returns the recorded success. In-flight
duplicates get 409. A crash-left `in_progress` row older than 10 minutes is marked `abandoned`.
Spec 009's reuse of an open PR/review branch covers a lost provider response.

**D6 — Eligibility.** Only `config_pr` on a writable connection with determination `fail`.
Settings changes are immediate, un-reviewed writes — never agent-triggered.

**D7 — Preview hygiene.** The diff can contain repository text: control characters stripped,
secret-looking strings redacted (same `redact` as other untrusted text), field description says
it is data. Over 64 KiB → truncated and no `plan_id` (the agent must be able to see what it
approves).

**D8 — MCP coordination with spec 016.** The tool is a `TOOLS` entry whose handler calls the
existing `HangarAgentClient.request` with `segment`-encoded path parts; `server.py`/`client.py`
are untouched so the in-app HTTP transport (spec 016) picks it up from the registry.
