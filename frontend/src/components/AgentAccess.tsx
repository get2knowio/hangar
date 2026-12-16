/* Agent access (spec 008) — issue, list and revoke scoped MCP agent tokens.

   The token value is shown exactly once, right after issuing; Hangar stores only its digest
   and can never show it again. Everything here goes through the same access boundary as the
   rest of the UI. The channel itself is opt-in (HANGAR_AGENT_ACCESS=true on the server).
   Spec 012: the fix:pr scope (agent fix pull requests) is offered only while the server allows
   it (HANGAR_AGENT_FIX_PR=true), for one connection and an explicit repository list, and with
   a shorter maximum expiry — the server enforces the same rules. */

import { useState } from "react";

import type { AgentTokenInfo, ConnectionCard, IssuedAgentToken } from "../lib/api";
import { useAgentTokens, useIssueAgentToken, useRevokeAgentToken } from "../lib/api";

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
  return t.active ? "active" : "inactive";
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
  const repoNames = [...new Set(repoText.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean))];
  const maxDays = fixPrOn ? data.fix_pr_max_expiry_days : data.max_expiry_days;
  const effectiveDays = Math.min(days, maxDays);
  // A fix:pr token names one connection and the repositories it may open PRs for.
  const fixPrReady = !fixPrOn || (selected.length === 1 && repoNames.length > 0);
  const canIssue = name.trim().length > 0 && selected.length > 0 && fixPrReady && !issue.isPending;
  const toggle = (id: string) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));

  return (
    <section aria-label="Agent access">
      <div style={label}>Agent access — MCP tokens</div>
      <div style={box}>
        {!data.agent_access_enabled ? (
          <p style={{ margin: 0, color: "var(--fg-2)" }}>
            The agent channel is off. Set <code className="mono">HANGAR_AGENT_ACCESS=true</code> and
            restart Hangar to let a coding agent read findings over MCP (at{" "}
            <code className="mono">/mcp</code>) with a scoped token. See docs/agent-mcp.md.
          </p>
        ) : (
          <>
            <p style={{ margin: "0 0 10px", color: "var(--fg-2)" }}>
              A token lets a coding agent read this fleet’s findings for the connections you pick
              (and, with “verify”, ask Hangar for one bounded re-read of a repository). It never
              grants provider credentials.{" "}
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
                <input type="checkbox" checked={verify} onChange={(e) => setVerify(e.target.checked)} />{" "}
                Allow verify (bounded re-read)
              </label>
              {data.agent_fix_pr_enabled && (
                <label>
                  <input type="checkbox" checked={fixPr} onChange={(e) => setFixPr(e.target.checked)} />{" "}
                  Allow fix PRs (fix:pr)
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
                <select aria-label="Expiry" value={effectiveDays} onChange={(e) => setDays(Number(e.target.value))}>
                  {[...new Set([1, 7, 30, maxDays])].filter((d) => d <= maxDays).map((d) => (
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
                A fix-PR token needs exactly one connection and the repositories it may open pull
                requests for.
              </p>
            )}
            {issue.isError && (
              <p role="alert" style={{ color: "var(--warn)", margin: "8px 0 0" }}>
                {issue.error.message}
              </p>
            )}
            {issued && (
              <div role="status" style={{ marginTop: 12, padding: 10, border: "1px solid var(--border-2)", borderRadius: 6 }}>
                <div style={{ fontWeight: 600 }}>Copy this token now — Hangar will not show it again.</div>
                <code className="mono" data-testid="issued-token" style={{ display: "block", wordBreak: "break-all", margin: "6px 0" }}>
                  {issued.token}
                </code>
                <p style={{ margin: "0 0 8px", color: "var(--fg-2)" }} data-testid="mcp-endpoint">
                  Point the agent’s MCP client (streamable HTTP) at{" "}
                  <code className="mono">{`${window.location.origin}/mcp`}</code> and send the token as
                  the header <code className="mono">Authorization: Bearer …</code> — never in a URL.
                  See docs/agent-mcp.md.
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
                      {t.repos ? t.repos.map((r) => `${r.connection_id}/${r.repo_id}`).join(", ") : t.connection_ids.join(", ")}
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
                          <button style={{ ...button, color: "var(--warn)" }} onClick={() => setConfirming(t.id)}>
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
