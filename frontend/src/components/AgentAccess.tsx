/* Agent access (spec 008) — issue, list and revoke scoped MCP agent tokens.

   The token value is shown exactly once, right after issuing; Hangar stores only its digest
   and can never show it again. Everything here goes through the same access boundary as the
   rest of the UI. The channel itself is opt-in: an operator switches it on or off here (with
   a confirmation, audited), HANGAR_AGENT_ACCESS is only the default until someone does, and a
   host operator can lock it with HANGAR_AGENT_ACCESS_LOCKED. While it is off no token can be
   issued and existing tokens are suspended (not deleted).
   Spec 012: the fix:pr scope (agent fix pull requests) is offered only while the server allows
   it (HANGAR_AGENT_FIX_PR=true), for one connection and an explicit repository list, and with
   a shorter maximum expiry — the server enforces the same rules.
   HANGAR_AGENT_AUTH=platform: an authenticating platform in front of Hangar owns agent identity
   and access, so this screen shows only the switch, where the agent paths answer from, the
   service token's scope and any tokens issued earlier (suspended, to revoke); Hangar issues
   none. It never shows Hangar's own MCP URL in that mode: the agent paths answer only the
   platform's network (HANGAR_AGENT_PLATFORM_PEERS) and agents connect through the platform. The service token's
   scope (connections, verify) is offered in both modes whenever a service token is configured. */

import { useState } from "react";

import type {
  AgentAccessSetting,
  AgentTokenInfo,
  ConnectionCard,
  IssuedAgentToken,
  ServiceTokenScope,
} from "../lib/api";
import {
  useAgentAccess,
  useAgentTokens,
  useIssueAgentToken,
  useRevokeAgentToken,
  useSetServiceTokenScope,
  useSwitchAgentAccess,
} from "../lib/api";

const label: React.CSSProperties = {
  fontSize: 11,
  fontWeight: 700,
  textTransform: "uppercase",
  letterSpacing: "0.06em",
  color: "var(--muted)",
  marginBottom: 10,
};
const box: React.CSSProperties = {
  border: "1px solid var(--border)",
  borderRadius: 8,
  background: "var(--surface)",
  padding: "14px 16px",
  marginBottom: 22,
  fontSize: 12,
};
const button: React.CSSProperties = {
  fontSize: 11,
  fontWeight: 600,
  border: "1px solid var(--border)",
  borderRadius: 6,
  padding: "4px 10px",
  cursor: "pointer",
  background: "transparent",
  fontFamily: "inherit",
};

function tokenState(t: AgentTokenInfo, now: number): string {
  if (t.revoked_at) return "revoked";
  if (Date.parse(t.expires_at) <= now) return "expired";
  if (t.suspended)
    return t.suspended_reason === "platform_managed" ? "suspended (platform-managed)" : "suspended";
  return t.active ? "active" : "inactive";
}

/* Where the switch's state comes from, in words (structured fields only — never parsed). */
function sourceText(s: AgentAccessSetting): string {
  if (s.locked) {
    return `Locked by the host operator (HANGAR_AGENT_ACCESS_LOCKED): HANGAR_AGENT_ACCESS=${String(
      s.environment_default,
    )} decides and it cannot be changed here.`;
  }
  if (s.source === "hangar" && s.updated_at) {
    return `Turned ${s.enabled ? "on" : "off"} in Hangar on ${s.updated_at.slice(0, 10)} by ${
      s.updated_by ?? "unknown"
    }.`;
  }
  if (s.source === "invalid") {
    return "The choice stored in Hangar is unreadable, so agent access is refused (HANGAR_AGENT_ACCESS is not consulted). Switch it on, or pin it off, to store a valid choice.";
  }
  return `Follows HANGAR_AGENT_ACCESS=${String(
    s.environment_default,
  )} (not switched in Hangar yet) — switching, or pinning, stores your choice and the variable no longer changes it.`;
}

/* Where the service token's scope comes from, in words (structured fields only). */
function scopeSourceText(scope: ServiceTokenScope): string {
  if (scope.source === "invalid") {
    return "The scope stored in Hangar is unreadable, so the service token reaches no connection and cannot verify. Save a scope to repair it.";
  }
  if (scope.source === "hangar" && scope.updated_at) {
    return `Scoped in Hangar on ${scope.updated_at.slice(0, 10)} by ${scope.updated_by ?? "unknown"}.`;
  }
  return `Not scoped in Hangar yet: every connection; verify follows HANGAR_AGENT_SERVICE_TOKEN_VERIFY=${String(
    scope.environment_verify,
  )}.`;
}

/* The service token's scope: every connection or a chosen list, and whether it may verify (never
   fix:pr). Remounted (keyed) whenever the server's stored scope changes, so the form starts from
   what is in effect. */
function ServiceTokenScopeControls({
  scope,
  connections,
}: {
  scope: ServiceTokenScope;
  connections: ConnectionCard[];
}) {
  const save = useSetServiceTokenScope();
  const [all, setAll] = useState(scope.all_connections);
  const [ids, setIds] = useState<string[]>(scope.connection_ids);
  const [verifyChoice, setVerify] = useState(scope.verify);
  // HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED: the variable decides and the control is disabled.
  const verify = scope.verify_locked ? scope.environment_verify : verifyChoice;
  // Removing a connection drops it from the stored scope on the server, so an id here that is
  // not a current connection is an edge case (a connection list still loading, say): it reaches
  // nothing, and its id is never reused while listed.
  const known = new Set(connections.map((c) => c.id ?? ""));
  const gone = scope.all_connections ? [] : scope.connection_ids.filter((id) => !known.has(id));
  const sameIds =
    [...ids].sort().join("\n") === [...scope.connection_ids].sort().join("\n") ||
    (all && scope.all_connections);
  const changed =
    scope.source !== "hangar" || all !== scope.all_connections || verify !== scope.verify || !sameIds;
  const toggle = (id: string) => setIds((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  return (
    <fieldset
      aria-label="Service token scope"
      data-testid="service-token-scope"
      style={{ border: "1px solid var(--border-2)", borderRadius: 6, margin: "8px 0 0", padding: "8px 10px" }}
    >
      <legend style={{ fontSize: 11, color: "var(--muted)" }}>Service token scope</legend>
      <p style={{ margin: "0 0 6px", color: "var(--fg-2)" }} data-testid="service-token-scope-source">
        {scopeSourceText(scope)}
      </p>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center" }}>
        <label>
          <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> All connections
          (including ones added later)
        </label>
        {!all &&
          connections.map((c) => (
            <label key={c.id}>
              <input
                type="checkbox"
                aria-label={`Service token may read ${c.label}`}
                checked={ids.includes(c.id ?? "")}
                onChange={() => toggle(c.id ?? "")}
              />{" "}
              {c.label}
            </label>
          ))}
        <label>
          <input
            type="checkbox"
            aria-label="Service token may verify"
            checked={verify}
            disabled={scope.verify_locked}
            onChange={(e) => setVerify(e.target.checked)}
          />{" "}
          Allow verify (bounded re-read)
          {scope.verify_locked && (
            <span style={{ color: "var(--fg-2)" }} data-testid="service-token-verify-locked">
              {" "}
              — locked by the host operator (HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED):
              HANGAR_AGENT_SERVICE_TOKEN_VERIFY={String(scope.environment_verify)} decides
            </span>
          )}
        </label>
        <button
          style={{ ...button, color: "var(--accent)" }}
          disabled={!changed || save.isPending}
          onClick={() =>
            save.mutate({
              all_connections: all,
              connection_ids: all ? [] : ids.filter((id) => known.has(id)),
              verify,
            })
          }
        >
          Save scope
        </button>
      </div>
      {!all && ids.filter((id) => known.has(id)).length === 0 && (
        <p style={{ margin: "6px 0 0", color: "var(--warn)" }}>
          No connection chosen: the service token will read nothing.
        </p>
      )}
      {gone.length > 0 && (
        <p style={{ margin: "6px 0 0", color: "var(--fg-2)" }} data-testid="service-token-scope-gone">
          The stored scope lists ids that are not current connections; they reach nothing, Hangar gives no new
          connection those ids, and saving drops them: <code className="mono">{gone.join(", ")}</code>.
        </p>
      )}
      <p style={{ margin: "6px 0 0", color: "var(--fg-2)" }}>It can never open pull requests (no fix:pr).</p>
      {save.isError && (
        <p role="alert" style={{ color: "var(--warn)", margin: "6px 0 0" }}>
          {save.error.message}
        </p>
      )}
    </fieldset>
  );
}

function AgentAccessSwitch({
  fixPrEnabled,
  connections,
}: {
  fixPrEnabled: boolean;
  connections: ConnectionCard[];
}) {
  const setting = useAgentAccess();
  const toggle = useSwitchAgentAccess();
  const [confirming, setConfirming] = useState(false);
  const s = setting.data;
  if (setting.isError) {
    return (
      <p role="alert" style={{ margin: "0 0 12px", color: "var(--warn)" }}>
        Couldn’t load the agent access setting.
      </p>
    );
  }
  if (!s) return null;
  const endpoint = `${window.location.origin}${s.mcp_path}`;
  const next = !s.enabled;
  const platform = s.agent_auth === "platform";
  const scope = s.service_token_scope;
  return (
    <div style={{ marginBottom: 14, paddingBottom: 12, borderBottom: "1px solid var(--border-2)" }}>
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <label style={{ display: "flex", gap: 8, alignItems: "center", fontWeight: 600 }}>
          <input
            type="checkbox"
            role="switch"
            aria-label="Agent access (MCP)"
            /* While the confirmation is open the box shows the state being asked for, so a click
               visibly does something; nothing is stored until "Turn on" / "Turn off". Clicking it
               again backs out, like Cancel. */
            checked={confirming && !s.locked ? next : s.enabled}
            aria-describedby={confirming && !s.locked ? "agent-access-pending" : undefined}
            disabled={s.locked || toggle.isPending}
            onChange={() => setConfirming((c) => !c)}
          />
          Agent access (MCP) is {s.enabled ? "on" : "off"}
        </label>
        {confirming && !s.locked && (
          <span
            id="agent-access-pending"
            style={{ color: "var(--accent)" }}
            data-testid="agent-access-pending"
          >
            Pending — confirm below to turn agent access {next ? "on" : "off"}
          </span>
        )}
        <span style={{ color: "var(--fg-2)" }} data-testid="agent-access-source">
          {sourceText(s)}
        </span>
        {!s.locked && s.source !== "hangar" && (
          /* Store the state already in effect, so a later change of HANGAR_AGENT_ACCESS (or an
             unreadable stored value) no longer decides it. Opens or closes nothing now. */
          <button style={button} disabled={toggle.isPending} onClick={() => toggle.mutate(s.enabled)}>
            {s.enabled ? "Pin on" : "Pin off"}
          </button>
        )}
      </div>
      {platform ? (
        /* No URL here: in platform mode /mcp and /api/v1/agent/ answer only the platform's own
           network, so Hangar's address is not one an agent can use. */
        <p style={{ margin: "6px 0 0", color: "var(--fg-2)" }} data-testid="agent-access-endpoint">
          {s.platform_peers_configured
            ? "Reachable only from the platform's network (HANGAR_AGENT_PLATFORM_PEERS) — agents connect through the platform."
            : "Reachable from no network: HANGAR_AGENT_PLATFORM_PEERS is not set, so the agent paths answer no one."}
          {s.enabled ? "" : " Agent access is off, so the platform is refused too."}
        </p>
      ) : (
        <p style={{ margin: "6px 0 0", color: "var(--fg-2)" }} data-testid="agent-access-endpoint">
          MCP endpoint: <code className="mono">{endpoint}</code>
          {s.enabled ? "" : " (refuses every request while agent access is off)"}
        </p>
      )}
      {/* The host operator's service token (HANGAR_AGENT_SERVICE_TOKEN): status only — Hangar
          never returns, and this screen never shows, its value. It is set and rotated in the
          environment, not here. */}
      {platform && (
        <p style={{ margin: "6px 0 0", color: "var(--fg-2)" }} data-testid="agent-auth-platform">
          Agent tokens are managed by the authenticating platform in front of Hangar
          (HANGAR_AGENT_AUTH=platform).
        </p>
      )}
      <p style={{ margin: "6px 0 0", color: "var(--fg-2)" }} data-testid="agent-service-token">
        {s.service_token_configured
          ? `Service token: configured (from HANGAR_AGENT_SERVICE_TOKEN) — read-only, cannot open pull requests; ${
              s.service_token_verify
                ? "may request verifications (fresh provider reads)"
                : "cannot request verifications"
            }; suspended while agent access is off${s.enabled ? "." : " (suspended now)."}`
          : "Service token: not configured."}
      </p>
      {s.service_token_configured && scope && (
        <ServiceTokenScopeControls
          key={`${scope.source}|${scope.updated_at ?? ""}`}
          scope={scope}
          connections={connections}
        />
      )}
      {confirming && !s.locked && (
        <div
          role="dialog"
          aria-label={next ? "Turn on agent access" : "Turn off agent access"}
          style={{ marginTop: 10, padding: 10, border: "1px solid var(--border-2)", borderRadius: 6 }}
        >
          {next && platform ? (
            <p style={{ margin: "0 0 8px" }}>
              Turning agent access on lets the authenticating platform in front of Hangar call{" "}
              <code className="mono">/mcp</code> (and <code className="mono">/api/v1/agent/</code>) from its own
              network with the service token, within the scope shown here: read findings, fix plans and verification
              results, and — if verify is allowed — ask for a bounded re-read of a repository. It cannot open
              pull requests or change anything. Hangar issues no agent tokens in this mode.
            </p>
          ) : next ? (
            <p style={{ margin: "0 0 8px" }}>
              Turning agent access on lets a coding agent that holds a token you issue call Hangar at{" "}
              <code className="mono">{endpoint}</code> (and <code className="mono">/api/v1/agent/</code>).
              With a token it can read findings, fix plans and verification results for the connections you
              choose, and — with “verify” — ask for a bounded re-read of a repository.{" "}
              {fixPrEnabled
                ? "Fix pull requests are allowed on this instance (HANGAR_AGENT_FIX_PR), so a token you give the fix:pr scope may open the exact fix PR Hangar previewed — never a push, merge or settings change."
                : "It cannot open pull requests or change anything."}{" "}
              Tokens are scoped, expire and can be revoked; nothing is issued until you issue one.
            </p>
          ) : (
            <p style={{ margin: "0 0 8px" }}>
              Turning agent access off refuses every agent request at once, on{" "}
              <code className="mono">{platform ? s.mcp_path : endpoint}</code> and{" "}
              <code className="mono">/api/v1/agent/</code>.
              {platform
                ? " The platform's service token is refused until agent access is turned back on."
                : " Existing tokens are suspended, not deleted: they work again if agent access is turned back on. Revoke a token to end it for good."}
            </p>
          )}
          <button
            style={{ ...button, color: next ? "var(--accent)" : "var(--warn)" }}
            disabled={toggle.isPending}
            onClick={() => toggle.mutate(next, { onSettled: () => setConfirming(false) })}
          >
            {next ? "Turn on" : "Turn off"}
          </button>{" "}
          <button style={button} onClick={() => setConfirming(false)}>
            Cancel
          </button>
        </div>
      )}
      {toggle.isError && (
        <p role="alert" style={{ color: "var(--warn)", margin: "8px 0 0" }}>
          {toggle.error.message}
        </p>
      )}
    </div>
  );
}

export function AgentAccess({ connections }: { connections: ConnectionCard[] }) {
  const tokens = useAgentTokens();
  const issue = useIssueAgentToken();
  const revoke = useRevokeAgentToken();
  const [name, setName] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [verify, setVerify] = useState(false);
  const [fixPr, setFixPr] = useState(false);
  const [repoText, setRepoText] = useState("");
  const [days, setDays] = useState(30);
  const [issued, setIssued] = useState<IssuedAgentToken | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  // Captured once per mount: expiry is display-only here (the server's `active` is the truth).
  const [now] = useState(() => Date.now());

  const data = tokens.data;
  if (tokens.isError) {
    return (
      <div style={box} role="alert">
        Couldn’t load agent tokens.
      </div>
    );
  }
  if (!data) return null;

  const fixPrOn = fixPr && data.agent_fix_pr_enabled;
  const repoNames = [
    ...new Set(
      repoText
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  ];
  const maxDays = fixPrOn ? data.fix_pr_max_expiry_days : data.max_expiry_days;
  const effectiveDays = Math.min(days, maxDays);
  // A fix:pr token names one connection and the repositories it may open PRs for.
  const fixPrReady = !fixPrOn || (selected.length === 1 && repoNames.length > 0);
  const canIssue = name.trim().length > 0 && selected.length > 0 && fixPrReady && !issue.isPending;
  const toggle = (id: string) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));

  if (data.agent_auth === "platform") {
    /* Hangar issues no token here: only the earlier ones, so they can be revoked. */
    const earlier = data.tokens.filter((t) => !t.revoked_at);
    return (
      <section aria-label="Agent access">
        <div style={label}>Agent access — MCP</div>
        <div style={box}>
          <AgentAccessSwitch fixPrEnabled={false} connections={connections} />
          {earlier.length > 0 && (
            <div data-testid="platform-earlier-tokens">
              <p style={{ margin: "0 0 6px", color: "var(--fg-2)" }}>
                Tokens issued in Hangar earlier are suspended and not honoured while the platform manages
                agent access. Revoke them to end them for good.
              </p>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {earlier.map((t) => (
                  <li key={t.id} style={{ marginBottom: 4 }}>
                    {t.name}{" "}
                    <span style={{ color: "var(--fg-2)" }}>
                      — issued by {t.issued_by}; {tokenState(t, now)}
                    </span>{" "}
                    {confirming === t.id ? (
                      <button
                        style={{ ...button, color: "var(--warn)" }}
                        onClick={() => revoke.mutate(t.id, { onSettled: () => setConfirming(null) })}
                      >
                        Confirm revoke
                      </button>
                    ) : (
                      <button style={{ ...button, color: "var(--warn)" }} onClick={() => setConfirming(t.id)}>
                        Revoke
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {revoke.isError && (
            <p role="alert" style={{ color: "var(--warn)", margin: "8px 0 0" }}>
              {revoke.error.message}
            </p>
          )}
        </div>
      </section>
    );
  }

  return (
    <section aria-label="Agent access">
      <div style={label}>Agent access — MCP tokens</div>
      <div style={box}>
        <AgentAccessSwitch fixPrEnabled={data.agent_fix_pr_enabled ?? false} connections={connections} />
        {!data.agent_access_enabled ? (
          <p style={{ margin: 0, color: "var(--fg-2)" }} data-testid="issue-disabled">
            Agent access is off, so no token can be issued
            {data.tokens.some((t) => t.suspended)
              ? " and the tokens below are suspended (not deleted; they work again when it is turned back on)"
              : ""}
            . Turn it on above to let a coding agent read findings over MCP with a scoped token. See
            docs/agent-mcp.md.
          </p>
        ) : (
          <>
            <p style={{ margin: "0 0 10px", color: "var(--fg-2)" }}>
              A token lets a coding agent read this fleet’s findings for the connections you pick (and, with
              “verify”, ask Hangar for one bounded re-read of a repository). It never grants provider
              credentials.{" "}
              {data.agent_fix_pr_enabled
                ? "With “fix PRs” it may ask Hangar to open the exact fix pull request Hangar previewed, for the repositories you list — never a push, merge or settings change."
                : "It grants no write access."}{" "}
              It is bound to the current access mode and to you; revoke it at any time.
            </p>
            <div style={{ display: "flex", gap: 14, flexWrap: "wrap", alignItems: "center" }}>
              <label>
                Name{" "}
                <input
                  aria-label="Token name"
                  value={name}
                  maxLength={64}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="laptop agent"
                />
              </label>
              <fieldset style={{ border: "none", padding: 0, margin: 0 }}>
                <legend style={{ fontSize: 11, color: "var(--muted)" }}>Connections</legend>
                {connections.map((c) => (
                  <label key={c.id} style={{ marginRight: 10 }}>
                    <input
                      type="checkbox"
                      checked={selected.includes(c.id ?? "")}
                      onChange={() => toggle(c.id ?? "")}
                    />{" "}
                    {c.label}
                  </label>
                ))}
              </fieldset>
              <label>
                <input type="checkbox" checked={verify} onChange={(e) => setVerify(e.target.checked)} /> Allow
                verify (bounded re-read)
              </label>
              {data.agent_fix_pr_enabled && (
                <label>
                  <input type="checkbox" checked={fixPr} onChange={(e) => setFixPr(e.target.checked)} /> Allow
                  fix PRs (fix:pr)
                </label>
              )}
              {fixPrOn && (
                <label>
                  Repositories{" "}
                  <input
                    aria-label="Repositories"
                    value={repoText}
                    onChange={(e) => setRepoText(e.target.value)}
                    placeholder="api, web"
                  />
                </label>
              )}
              <label>
                Expires in{" "}
                <select
                  aria-label="Expiry"
                  value={effectiveDays}
                  onChange={(e) => setDays(Number(e.target.value))}
                >
                  {[...new Set([1, 7, 30, maxDays])]
                    .filter((d) => d <= maxDays)
                    .map((d) => (
                      <option key={d} value={d}>
                        {d} days
                      </option>
                    ))}
                </select>
              </label>
              <button
                style={{ ...button, color: "var(--accent)" }}
                disabled={!canIssue}
                onClick={() =>
                  issue.mutate(
                    {
                      name: name.trim(),
                      connection_ids: selected,
                      repos: fixPrOn
                        ? repoNames.map((repo_id) => ({ connection_id: selected[0], repo_id }))
                        : null,
                      scopes: [
                        "findings:read",
                        ...(verify ? (["verify"] as const) : []),
                        ...(fixPrOn ? (["fix:pr"] as const) : []),
                      ],
                      expires_in_days: effectiveDays,
                    },
                    {
                      onSuccess: (t) => {
                        setIssued(t);
                        setName("");
                        setSelected([]);
                        setVerify(false);
                        setFixPr(false);
                        setRepoText("");
                      },
                    },
                  )
                }
              >
                Issue token
              </button>
            </div>
            {fixPrOn && !fixPrReady && (
              <p style={{ color: "var(--fg-2)", margin: "8px 0 0" }}>
                A fix-PR token needs exactly one connection and the repositories it may open pull requests
                for.
              </p>
            )}
            {issue.isError && (
              <p role="alert" style={{ color: "var(--warn)", margin: "8px 0 0" }}>
                {issue.error.message}
              </p>
            )}
            {issued && (
              <div
                role="status"
                style={{ marginTop: 12, padding: 10, border: "1px solid var(--border-2)", borderRadius: 6 }}
              >
                <div style={{ fontWeight: 600 }}>Copy this token now — Hangar will not show it again.</div>
                <code
                  className="mono"
                  data-testid="issued-token"
                  style={{ display: "block", wordBreak: "break-all", margin: "6px 0" }}
                >
                  {issued.token}
                </code>
                <p style={{ margin: "0 0 8px", color: "var(--fg-2)" }} data-testid="mcp-endpoint">
                  Point the agent’s MCP client (streamable HTTP) at{" "}
                  <code className="mono">{`${window.location.origin}/mcp`}</code> and send the token as the
                  header <code className="mono">Authorization: Bearer …</code> — never in a URL. See
                  docs/agent-mcp.md.
                </p>
                <button style={button} onClick={() => setIssued(null)}>
                  I’ve stored it
                </button>
              </div>
            )}
          </>
        )}
        {data.tokens.length > 0 && (
          <table style={{ width: "100%", marginTop: 14, borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ textAlign: "left", color: "var(--muted)", fontSize: 11 }}>
                <th>Name</th>
                <th>Scopes</th>
                <th>Connections</th>
                <th>Issued by</th>
                <th>Expires</th>
                <th>Last used</th>
                <th>State</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.tokens.map((t) => {
                const state = tokenState(t, now);
                return (
                  <tr key={t.id} style={{ borderTop: "1px solid var(--border-2)" }}>
                    <td>{t.name}</td>
                    <td className="mono">{t.scopes.join(", ")}</td>
                    <td className="mono">
                      {t.repos
                        ? t.repos.map((r) => `${r.connection_id}/${r.repo_id}`).join(", ")
                        : t.connection_ids.join(", ")}
                    </td>
                    <td>{t.issued_by}</td>
                    <td>{t.expires_at.slice(0, 10)}</td>
                    <td>{t.last_used_at ? t.last_used_at.slice(0, 16).replace("T", " ") : "never"}</td>
                    <td>{state}</td>
                    <td style={{ textAlign: "right" }}>
                      {!t.revoked_at &&
                        (confirming === t.id ? (
                          <button
                            style={{ ...button, color: "var(--warn)" }}
                            onClick={() => revoke.mutate(t.id, { onSettled: () => setConfirming(null) })}
                          >
                            Confirm revoke
                          </button>
                        ) : (
                          <button
                            style={{ ...button, color: "var(--warn)" }}
                            onClick={() => setConfirming(t.id)}
                          >
                            Revoke
                          </button>
                        ))}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {revoke.isError && (
          <p role="alert" style={{ color: "var(--warn)", margin: "8px 0 0" }}>
            {revoke.error.message}
          </p>
        )}
      </div>
    </section>
  );
}
