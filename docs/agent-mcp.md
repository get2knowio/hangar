# Agent access over MCP (spec 008)

Hangar can let a coding agent (Claude Code, or any MCP client) diagnose one repository from
its checkout and verify a fix, without ever giving the agent a provider credential. The agent
talks to a small local stdio adapter, `hangar-mcp`. The adapter talks to your Hangar over
HTTPS with a scoped agent token.

It offers four read tools, plus one opt-in write tool:

| Tool | Scope | What it does |
|---|---|---|
| `hangar_resolve_repo` | `findings:read` | Maps the checkout's Git remote to a repository in the token's synced inventory. It never contacts the remote's host. |
| `hangar_list_findings` | `findings:read` | Lists Hangar's cached findings for one repository, from one consistent evaluation. They are the same determinations and score as the repo-detail screen. |
| `hangar_get_fix_plan` | `findings:read` | Explains one finding: the rule, what was observed, policy, constraints, validation, and suggestions (labelled as such). |
| `hangar_verify_fix` | `verify` | Starts one bounded fresh provider read of that repository and reports before/after for each check. |
| `hangar_open_fix_pr` | `fix:pr` | Opens the exact fix pull request Hangar previewed in `hangar_get_fix_plan`, through the operator's own remediation path. Off unless `HANGAR_AGENT_FIX_PR=true`. See [Agent fix PRs](#agent-fix-prs-spec-012). |

To have an agent fix findings end to end (assess, prepare a local patch, or open one PR) with
these read-only tools, see [agent-workflow.md](agent-workflow.md) (spec 010).

The real-repository acceptance demo is tracked in
[#221](https://github.com/get2knowio/hangar/issues/221).

## Enable it

The channel is off unless you turn it on:

```bash
HANGAR_AGENT_ACCESS=true   # deploy/.env, then restart Hangar
```

When it is on, `/api/v1/access` reports an `agent-access` warning, so the channel is always
visible in the access posture.

**Forward-auth deployments.** Agent calls carry no SSO session. Your proxy must therefore
route `/api/v1/agent/` to Hangar **without** the forward-auth middleware, but still over the
same trusted path: the same proxy, with the same `HANGAR_TRUSTED_PROXY_CIDR` and
`X-Hangar-Proxy-Secret` header (`HANGAR_TRUSTED_PROXY_SECRET`). Hangar refuses an agent
request that does not come from the trusted proxy, and on that path the agent token is the
credential.

Because nothing on the agent route authenticates the user, the route **must remove the
identity header** (`HANGAR_FORWARD_AUTH_USER_HEADER`, default `Remote-User`) from client
requests. Hangar refuses an agent request that carries a non-allowed identity. However,
Hangar cannot tell which proxy router forwarded a request. If a proxy ever matched the agent
route on one spelling of a path and forwarded another (for example `/api/v1/agent/../…`), a
client-supplied identity header would otherwise reach an operator route. Here is a Traefik
example: a second router with a higher priority, no SSO middleware, and a headers middleware
that clears the identity and sets the proxy secret. An empty value removes the header.

```yaml
labels:
  - traefik.http.routers.hangar-agent.rule=Host(`hangar.lan`) && PathPrefix(`/api/v1/agent/`)
  - traefik.http.routers.hangar-agent.priority=100
  - traefik.http.routers.hangar-agent.middlewares=hangar-agent-headers   # NOT the SSO middleware
  - traefik.http.middlewares.hangar-agent-headers.headers.customrequestheaders.Remote-User=
  - traefik.http.middlewares.hangar-agent-headers.headers.customrequestheaders.X-Hangar-Proxy-Secret=${HANGAR_TRUSTED_PROXY_SECRET}
```

Owner review: this proxy rule is the one deployment change the agent channel requires. It is
the reason the channel is opt-in.

**OIDC deployments.** `/api/v1/agent/` accepts only the bearer token. Session cookies are
ignored there.

## Issue a token

On **Providers → Agent access**, name the token, pick the connections it may read, tick
"Allow verify" only if the agent should be able to trigger re-reads, and choose an expiry
(at most 90 days). Copy the token right away. Hangar stores only its SHA-256 digest and
cannot show it again.

## Configure the agent

```bash
pip install 'hangar[mcp]'      # or: uv tool install 'hangar[mcp]'
printf '%s' 'hgr_at_…' > ~/.config/hangar/agent-token && chmod 600 ~/.config/hangar/agent-token
```

Claude Code (`.mcp.json` or `claude mcp add`):

```json
{
  "mcpServers": {
    "hangar": {
      "command": "hangar-mcp",
      "env": {
        "HANGAR_MCP_URL": "https://hangar.lan",
        "HANGAR_MCP_TOKEN_FILE": "/home/me/.config/hangar/agent-token"
      }
    }
  }
}
```

| Variable | Meaning |
|---|---|
| `HANGAR_MCP_URL` | Hangar's URL. It must use `https://`. `http://` is allowed only for loopback. It may not contain credentials, a query or a fragment. |
| `HANGAR_MCP_TOKEN_FILE` / `HANGAR_MCP_TOKEN` | The agent token. Prefer the file. |
| `HANGAR_MCP_CA_BUNDLE` | Optional CA bundle for a private CA. |

At startup the adapter calls `/api/v1/agent/whoami`. If Hangar rejects the token, the adapter
exits with code 2 and a message on stderr that names the error code. The message never
contains the token.

## Revoke

On **Providers → Agent access**, click **Revoke**, then **Confirm revoke**. The next agent
call fails with `invalid_token`, and the agent's tool list becomes empty. Tokens also stop
working when any of these happens:

- they expire;
- the access mode changes from the one they were issued under;
- their issuer is no longer allowed: removed from `HANGAR_FORWARD_AUTH_ALLOWED_USER`, or no
  longer admitted by the OIDC allowlist.

## How verification stays honest

- A recorded remediation, an open PR, or a "Mark merged" click is **not** a pass.
  `hangar_verify_fix` reads the provider again and evaluates the fresh snapshot **without**
  the remediation overlay. A check counts as `verified_pass` only if that read says so.
- The outcome is `verified` only when every requested check is `verified_pass`. If any check
  still fails, the outcome is `not_verified`. Anything else is `inconclusive`: unknowns, no
  fresh snapshot, or an `expected_revision` the read does not confirm.
- **Revisions.** The GitHub and Gitea adapters record the default-branch head commit each read
  evaluated, and every file read of that interrogation is pinned to it
  ([#222](https://github.com/get2knowio/hangar/issues/222)). `hangar_list_findings` and
  `hangar_get_fix_plan` return it as `observed_revision`. Pass `expected_revision` (a commit
  SHA, 7 to 64 hex characters) to `hangar_verify_fix` and `revision.status` says:
  - `confirmed` — the read evaluated that commit; the outcome follows the checks.
  - `mismatch` — the read evaluated a different commit (yours is not merged yet, or newer
    commits landed). The outcome is `inconclusive` with `error_code: revision_mismatch`,
    never a pass, even if every check passes.
  - `unconfirmed` — the read could not name the commit it evaluated (an empty repository, an
    unreadable branch, a demo connection) or `expected_revision` is not a SHA. An all-pass
    outcome is downgraded to `inconclusive` with `error_code: revision_unconfirmed`.

  `observed_revision` is `null`, with `observed_revision_unavailable_reason`, when it is not
  known: `provider_does_not_report_revision` (demo connections), `revision_not_observed`
  (the last read could not determine the head, or the snapshot predates revision tracking),
  or `revision_superseded` (a webhook changed a determination after the last full read; the
  next read records the revision again). Settings, alerts and CI are repository state at the
  time of the read, not properties of a commit.
- On demo connections the read is simulated, and every response says `simulated: true`.
- If the provider is down or times out, the verification fails and the cached snapshot is
  left untouched. A live connection without a usable credential is never read anonymously.

## Limits

| Limit | Value |
|---|---|
| Agent requests per token | 120 per minute (429 `rate_limited`) |
| Verifications per repository | one in flight (409); one completed read per 60 s (429). Failures that never reached the provider are exempt. |
| Provider read during verification | 60 s timeout, no automatic retry. A row left pending for 180 s is reported `failed`/`abandoned`. |
| Adapter → Hangar | 30 s timeout, no retries, no redirects, responses capped at 256 KiB |
| Findings page | 1–100 (default 50). Cursors are bound to one evaluation; a stale cursor gets 409. |
| Check ids per verification | 32 |

## Threat model (summary)

- **The token is a bearer credential.** It is 256 bits of randomness with a recognisable
  `hgr_at_` prefix, so secret scanners can find a leaked one. Hangar stores only its SHA-256
  digest and compares in constant time. It accepts the token only under `/api/v1/agent/`,
  never on UI or operator routes.
- **One door.** The token is checked inside the same `ForwardAuthMiddleware` that guards the
  UI and API. Forward-auth still requires the trusted proxy. In `disabled` mode the token is
  the only check on `/api/v1/agent/`, and Hangar is unauthenticated there anyway.
- **Least privilege.** A token is limited to named connections (and optionally named
  repositories) and to `findings:read` (plus `verify` if you allow it). It cannot change
  policy, suppressions, connections or credentials. Without `fix:pr` it cannot open PRs. Repositories
  outside its scope return 404, as if they did not exist. Only a `fix:pr` token can open a pull
  request, and only as described below.
- **Provider credentials stay in Hangar.** The adapter never sees them. Verification uses the
  connection's stored credential server-side, under the same bounds as a sync.
- **Repository text is untrusted.** Descriptions and `.hangar.json` suppression reasons are
  returned only in fields named `untrusted_*`. Control characters are stripped, secret-looking
  strings are redacted, and the text is truncated to 300 characters. The tool descriptions and
  server instructions tell the agent to treat that text as data.
- **Remotes are parsed, never fetched.** A remote that contains credentials is refused, and
  the credentials are never echoed back.

## Agent fix PRs (spec 012)

An agent can ask Hangar to open the fix pull request Hangar itself would open for a failing
content check (a missing `SECURITY.md`, `LICENSE`, `CODEOWNERS`, templates, contributing guide,
Dependabot or release-please config, or a missing update cooldown). It is **off by default**.

**Enable it.** Set `HANGAR_AGENT_FIX_PR=true` (with `HANGAR_AGENT_ACCESS=true`) and restart.
The access posture then carries an `agent-fix-pr` warning. Unsetting it refuses every agent
write on the next request, including from tokens already issued.

**Issue a token.** On **Providers → Agent access**, tick "Allow fix PRs", pick exactly one
connection and list the repositories. Hangar refuses a `fix:pr` token without an explicit
repository list, or with an expiry over 30 days. Only an operator can issue one; an agent
token is never accepted on the issuing endpoint.

**How an agent uses it.**

1. `hangar_get_fix_plan` on a failing content check. For a `fix:pr` token, Hangar reads the
   provider and returns `diff_preview` (the exact unified diff), `proposed_change` (path, base
   branch and commit, review branch, title, side effects) and a `plan_id`, valid for 15 minutes.
2. The agent reviews the diff, then calls `hangar_open_fix_pr` with that `plan_id`.
3. A maintainer reviews and merges the pull request. Then `hangar_verify_fix`.

### What a `plan_id` binds

A `plan_id` is signed with a key that exists only in the running Hangar process. It binds:

- the agent token that asked for it;
- the connection, repository and check;
- the evaluation (`evaluation_id`: every finding, the remediation overlay and recorded PRs);
- the policy version;
- the default-branch commit Hangar's evaluation read (`observed_revision`);
- the exact change: the preview's digest over path, base branch, base commit, review branch
  and file content;
- an expiry 15 minutes out.

Hangar issues one only when the finding is a confirmed failure, its fix is a pull request,
the connection can write, and the commit the provider reports now is the commit Hangar
evaluated. Otherwise `plan_id` is `null` and `plan_id_unavailable_reason` starts with a code:
`scope_required`, `agent_writes_disabled`, `operator_handoff`, `not_failing`,
`read_only_connection`, `revision_unavailable`, `revision_moved`, `content_unsafe`,
`credential_unavailable`, `provider_unavailable`, `preview_rate_limited`, `preview_too_large`
or `preview_redacted` (the diff quotes control characters or secret-looking text Hangar hid, so
the preview is not exactly what would be written).

### What invalidates it

Expiry; a Hangar restart; another token; another repository or check; any change to the
evaluation, the policy or the evaluated commit; a change to what would be written (the branch
moved, the file changed, a review branch appeared), which Hangar detects by planning again
against the provider at write time; the finding no longer failing or no longer fixable by a PR
here; the token revoked, expired or its issuer no longer admitted; or the switch turned off.

### What the agent can never do

Push to or update the default branch, merge, force-push, delete a branch, change a setting,
open a PR for a check that is not failing, open a second PR for the same check, change policy
or suppressions, or issue or extend a token. The write runs through the same remediation code
as an operator's "Open fix PR" click: a PR from a `hangar/<check>` review branch, reusing an
open PR or an existing review branch.

### What is audited

Every attempt that reaches the write path writes the normal remediation audit entry, with the
actor `agent:<token id>` (opened, opened from a reused branch, simulated, or failed). Reusing a
PR that is already open writes nothing, as for an operator. Each attempt is also recorded in
`agent_fix_requests` (token, connection, repository, check, status, PR, audit entry). Presenting
the same `plan_id` again returns that recorded result with `replayed: true` and calls nothing.

### Limits

| Limit | Default | Setting |
|---|---|---|
| Attempts per token | 10 per rolling 24 h (max 100) | `HANGAR_AGENT_FIX_PR_PER_TOKEN_DAILY` |
| Agent attempts per repository (per connection), all tokens | 3 per rolling hour (max 20) | `HANGAR_AGENT_FIX_PR_PER_REPO_HOURLY` |
| Previews (provider reads) per token | 30 per 10 minutes | — |
| `plan_id` lifetime | 15 minutes | — |

Over a limit, the call answers 429 `fix_pr_limit` with `retry_after_seconds`. Refusals before
the write path (a stale binding, a missing scope, a limit) do not count.

Hangar runs as one process. A deployment with several workers would hold several signing keys,
and a `plan_id` would then be refused by the workers that did not issue it. It is never
accepted wrongly.
