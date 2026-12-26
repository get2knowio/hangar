/* Providers & access (/providers) — access banner, connection cards, audit log
   (FR-021–FR-032). Access state is wired from /providers + /me (T074). */

import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { AgentAccess } from "../components/AgentAccess";
import { AuditLog } from "../components/AuditLog";
import {
  AddConnectionModal,
  RemoveConnectionModal,
  ReplaceCredentialModal,
  RepoPickerModal,
} from "../components/ConnectionModals";
import { ErrorState } from "../components/ErrorState";
import { useToast } from "../app/state";
import { useAccess, useAudit, useProviders, useSyncConnection } from "../lib/api";
import {
  CAPABILITY_LABEL,
  HEALTH_COLOR,
  SELECTION_LABEL,
  connectNotice,
  connectionHealth,
  credentialRejected,
  pathOf,
  READ_ONLY_TEXT,
} from "../lib/connections";
import { ago, attemptTone, describeAttempt, describeCoverage, refreshMessage } from "../lib/freshness";

export function Providers() {
  const { data, isLoading, isError, error, refetch } = useProviders();
  const audit = useAudit();
  const postureQuery = useAccess();
  const syncConn = useSyncConnection();
  const { show } = useToast();
  const [addOpen, setAddOpen] = useState(false);
  const [picker, setPicker] = useState<{ id: string; label: string } | null>(null);
  const [removing, setRemoving] = useState<{ id: string; label: string } | null>(null);
  const [replacing, setReplacing] = useState<{ id: string; label: string } | null>(null);
  const [params, setParams] = useSearchParams();

  // The "Connect with GitHub" flow returns the browser here with ?connected=<id> on success
  // or ?connect_error=<reason> on failure. On success, surface it and clear the query, then
  // immediately interrogate the new connection so its repo count populates now — a brand-new
  // connection has no snapshot yet, so the list would otherwise read "0 repos" until the
  // background poller's next cycle (the bug this handles). useSyncConnection polls the
  // connection's last_sync_at and invalidates providers/overview/scorecard once the first
  // snapshot lands; refetch() shows the new card right away in the meantime.
  const syncMutate = syncConn.mutate;
  useEffect(() => {
    // Spec 013: every return from the App flow ends in a named state (connected, reconnected,
    // approval pending, selection changed on GitHub, or an error) read from structured params.
    const notice = connectNotice(params);
    if (!notice) return;
    const connected = params.get("connected");
    show(notice.text, notice.tone);
    setParams({}, { replace: true });
    refetch();
    if (connected) {
      syncMutate(connected, {
        onError: () => show("Couldn’t auto-refresh — hit Refresh on the connection", "error"),
      });
    }
  }, [params, show, refetch, setParams, syncMutate]);

  if (isError) {
    return <ErrorState title="Couldn't load providers" error={error} onRetry={refetch} />;
  }
  if (isLoading || !data) {
    return <div role="status" style={{ padding: "24px 28px", color: "var(--muted)" }}>Loading providers…</div>;
  }

  // Spec 003: the banner reports the real posture from GET /access — never a hardcoded
  // "behind Traefik" claim. Until the posture loads, fall back to the mode /providers reports.
  const posture = postureQuery.data;
  const mode = posture?.mode ?? data.access?.mode ?? "disabled";
  const enforced = mode !== "disabled";
  const who = posture
    ? [...posture.identity.allowed_users, ...posture.identity.allowed_groups.map((g) => `group:${g}`)]
    : [];
  const trust =
    mode === "forward-auth" && posture
      ? [
          posture.proxy_trust.secret_configured ? "proxy secret" : null,
          posture.proxy_trust.cidrs.length ? `proxy CIDR ${posture.proxy_trust.cidrs.join(", ")}` : null,
        ]
          .filter(Boolean)
          .join(" + ")
      : "";

  return (
    <div style={{ padding: "24px 28px", maxWidth: 920 }}>
      <h1 style={{ margin: "0 0 4px", fontSize: 22, fontWeight: 700, letterSpacing: "-0.02em" }}>Providers & access</h1>
      <p style={{ margin: "0 0 20px", fontSize: 13, color: "var(--muted)" }}>
        The way in is a homelab construct. Talking to a platform is a provider construct. Decoupled on
        purpose.
      </p>

      <div
        aria-label="Access mode"
        style={{
          border: "1px solid var(--border)",
          borderRadius: 8,
          background: "var(--surface-2)",
          padding: "15px 18px",
          marginBottom: 24,
          display: "flex",
          alignItems: "center",
          gap: 16,
        }}
      >
        <span style={{ width: 9, height: 9, borderRadius: "50%", background: enforced ? "var(--pass)" : "var(--warn)", flex: "none" }} />
        <div style={{ flex: 1 }}>
          <div style={{ fontSize: 13, fontWeight: 600 }}>
            {mode === "forward-auth"
              ? "Access enforced by a trusted reverse proxy — forward-auth"
              : mode === "oidc"
                ? "Access enforced by OIDC sign-in"
                : "Access control disabled — evaluation mode"}
          </div>
          <div className="mono" style={{ fontSize: 11, color: "var(--muted)", marginTop: 3 }}>
            HANGAR_ACCESS_MODE={mode}
            {who.length ? ` · allowed=${who.join(", ")}` : ""}
            {trust ? ` · trusts ${trust}` : ""}
            {posture ? ` · bind ${posture.bind.host}` : ""} · fail-closed when unset
          </div>
        </div>
      </div>

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
        <div style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--muted)" }}>
          Provider connections
        </div>
        <button
          onClick={() => setAddOpen(true)}
          style={{ fontSize: 12, fontWeight: 600, color: "var(--fg)", border: "1px solid var(--border)", borderRadius: 6, padding: "5px 12px", cursor: "pointer", background: "transparent", fontFamily: "inherit" }}
        >
          + Add connection
        </button>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 12, marginBottom: 28 }}>
        {(data.connections ?? []).map((cn) => (
          <div key={cn.id} style={{ border: "1px solid var(--border)", borderRadius: 8, background: "var(--surface)", padding: "16px 18px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              {(() => {
                // The same health encoding as the topbar switcher, with its label shown — not a
                // hardcoded green (Constitution VIII).
                const health = connectionHealth(cn);
                return (
                  <span
                    data-testid="connection-health"
                    data-tone={health.tone}
                    title={health.detail}
                    style={{ display: "flex", alignItems: "center", gap: 6, flex: "none" }}
                  >
                    <span style={{ width: 9, height: 9, borderRadius: "50%", background: HEALTH_COLOR[health.tone] }} />
                    <span className="mono" style={{ fontSize: 14, fontWeight: 700 }}>
                      {cn.label}
                    </span>
                    <span style={{ fontSize: 11, color: "var(--muted)" }}>{health.label}</span>
                  </span>
                );
              })()}
              <span style={{ fontSize: 10, fontWeight: 600, color: "var(--fg-2)", border: "1px solid var(--border)", borderRadius: 4, padding: "2px 8px" }}>
                {cn.type}
              </span>
              <span
                data-testid="write-access"
                // Access is a fact, not a health signal: neutral, with what it means on hover.
                // Yellow on this card means the connection is stale or partly synced.
                title={cn.writes ? "Hangar can open fix PRs and change settings where the connection holds the grants" : READ_ONLY_TEXT}
                style={{
                  fontSize: 11,
                  fontWeight: 600,
                  color: "var(--fg-2)",
                  border: "1px solid var(--border)",
                  borderRadius: 5,
                  padding: "2px 9px",
                }}
              >
                {cn.write_label}
              </span>
              {cn.demo && (
                <span title="Sample data — not a live provider" style={{ fontSize: 10, fontWeight: 700, color: "var(--fg-2)", border: "1px dashed var(--border)", borderRadius: 4, padding: "2px 8px" }}>
                  Demo
                </span>
              )}
              {!cn.demo && pathOf(cn, data.connection_paths) && !cn.path_verified_live && (
                <span
                  data-testid="path-unverified"
                  title={`${pathOf(cn, data.connection_paths)?.label}: ${pathOf(cn, data.connection_paths)?.note}`}
                  style={{ fontSize: 10, fontWeight: 600, color: "var(--muted)", border: "1px dashed var(--border)", borderRadius: 4, padding: "2px 8px" }}
                >
                  Not verified against a live account
                </span>
              )}
              {credentialRejected(cn) && (
                <span
                  data-testid="credential-rejected"
                  title={
                    cn.credential_rejected_at
                      ? `The provider rejected this credential (expired, revoked or uninstalled); first seen ${new Date(cn.credential_rejected_at).toLocaleString()}`
                      : "The provider rejected this credential (expired, revoked or uninstalled)"
                  }
                  style={{ fontSize: 11, fontWeight: 600, color: "var(--warn)", background: "var(--warn-bg)", borderRadius: 5, padding: "3px 9px" }}
                >
                  Credential rejected
                </span>
              )}
              {(cn.credential_status === "missing" || cn.credential_status === "unreadable") && (
                <span style={{ fontSize: 11, fontWeight: 600, color: "var(--warn)", background: "var(--warn-bg)", borderRadius: 5, padding: "3px 9px" }}>
                  {cn.credential_status === "missing" ? "No credential" : "Credential unreadable"}
                </span>
              )}
              <span style={{ marginLeft: "auto", fontSize: 11, color: "var(--muted)" }}>synced {cn.synced}</span>
              {(() => {
                const pending = syncConn.isPending && syncConn.variables === cn.id;
                return (
                  <button
                    onClick={() =>
                      syncConn.mutate(cn.id ?? "", {
                        onSuccess: (result) => {
                          const m = refreshMessage(result, cn.label ?? "Connection");
                          show(m.text, m.tone);
                        },
                        onError: () => show(`Refresh failed · ${cn.label}`, "error"),
                      })
                    }
                    disabled={syncConn.isPending}
                    title="Re-interrogate this connection now"
                    style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11, fontWeight: 600, color: "var(--fg)", border: "1px solid var(--border)", borderRadius: 6, padding: "4px 10px", cursor: syncConn.isPending ? "default" : "pointer", background: "transparent", fontFamily: "inherit", opacity: syncConn.isPending && !pending ? 0.5 : 1 }}
                  >
                    <span style={{ display: "inline-block", animation: pending ? "hgspin .8s linear infinite" : undefined }}>↻</span>
                    {pending ? "Refreshing…" : "Refresh"}
                  </button>
                );
              })()}
              {credentialRejected(cn) &&
                (cn.connection_path === "github-app" ? (
                  <a
                    // Reconnect re-runs the one-click flow; the same org is updated in place.
                    href={`/api/v1/providers/github/app/new?base_url=${encodeURIComponent(cn.base_url ?? "https://github.com")}&writable=${cn.writes ? "true" : "false"}`}
                    style={{ fontSize: 11, fontWeight: 600, color: "var(--fg)", border: "1px solid var(--warn)", borderRadius: 6, padding: "4px 10px", textDecoration: "none" }}
                  >
                    Reconnect
                  </a>
                ) : (
                  <button
                    onClick={() => setReplacing({ id: cn.id ?? "", label: cn.label ?? "" })}
                    style={{ fontSize: 11, fontWeight: 600, color: "var(--fg)", border: "1px solid var(--warn)", borderRadius: 6, padding: "4px 10px", cursor: "pointer", background: "transparent", fontFamily: "inherit" }}
                  >
                    Replace credential
                  </button>
                ))}
              <button
                onClick={() => setPicker({ id: cn.id ?? "", label: cn.label ?? "" })}
                style={{ fontSize: 11, fontWeight: 600, color: "var(--fg)", border: "1px solid var(--border)", borderRadius: 6, padding: "4px 10px", cursor: "pointer", background: "transparent", fontFamily: "inherit" }}
              >
                Manage repos
              </button>
              <button
                onClick={() => setRemoving({ id: cn.id ?? "", label: cn.label ?? "" })}
                title="Remove this connection"
                style={{ fontSize: 11, fontWeight: 600, color: "var(--warn)", border: "1px solid var(--border)", borderRadius: 6, padding: "4px 10px", cursor: "pointer", background: "transparent", fontFamily: "inherit" }}
              >
                Remove
              </button>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(4,1fr)", gap: 14, marginTop: 14 }}>
              <Field label="Scope" value={cn.scope ?? ""} />
              <Field label="Auth" value={cn.auth_mode ?? ""} />
              <Field
                label="Repos"
                value={`${cn.repos} · ${SELECTION_LABEL[cn.selection ?? "all"] ?? cn.selection}`}
                mono
              />
              <Field label="Remediation" value={cn.remediation ?? ""} />
            </div>
            {!cn.demo && (cn.unavailable_capabilities ?? []).length > 0 && (
              // Shown, never requested: no "grant more access" prompt by default (spec 013).
              <div data-testid="unavailable-capabilities" style={{ fontSize: 11, color: "var(--muted)", marginTop: 12 }}>
                Unavailable on this connection:{" "}
                {(cn.unavailable_capabilities ?? [])
                  .map((u) => `${CAPABILITY_LABEL[u.capability] ?? u.capability} (needs ${u.needs})`)
                  .join("; ")}
              </div>
            )}
            {!cn.demo && (
              <div data-testid="freshness-facts" style={{ display: "grid", gridTemplateColumns: "repeat(3,1fr)", gap: 14, marginTop: 12 }}>
                <Field
                  label="Last attempt"
                  value={`${ago(cn.last_attempt_at)} · ${describeAttempt(cn.last_attempt)}`}
                  color={attemptTone(cn.last_attempt)}
                />
                <Field label="Last success" value={ago(cn.last_success_at)} color={cn.degraded ? "var(--warn)" : undefined} />
                <Field label="Coverage" value={describeCoverage(cn.coverage)} />
              </div>
            )}
          </div>
        ))}
      </div>

      <AgentAccess connections={data.connections ?? []} />

      <div style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--muted)", marginBottom: 10 }}>
        Audit log — every correction
      </div>
      <AuditLog rows={(audit.data ?? []).slice(0, 6)} />

      {addOpen && (
        <AddConnectionModal
          onClose={() => setAddOpen(false)}
          onAdded={(card) => {
            // Jump straight into picking repos for the freshly-added connection.
            setAddOpen(false);
            setPicker({ id: card.id ?? "", label: card.label ?? "" });
          }}
        />
      )}
      {picker && (
        <RepoPickerModal
          connectionId={picker.id}
          connectionLabel={picker.label}
          onClose={() => setPicker(null)}
        />
      )}
      {replacing && (
        <ReplaceCredentialModal
          connectionId={replacing.id}
          connectionLabel={replacing.label}
          onClose={() => setReplacing(null)}
        />
      )}
      {removing && (
        <RemoveConnectionModal
          connectionId={removing.id}
          connectionLabel={removing.label}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}

function Field({ label, value, mono, color }: { label: string; value: string; mono?: boolean; color?: string }) {
  return (
    <div>
      <div style={{ fontSize: 10, color: "var(--muted)", textTransform: "uppercase", letterSpacing: "0.04em" }}>{label}</div>
      <div className={mono ? "mono" : undefined} style={{ fontSize: 13, marginTop: 2, color }}>
        {value}
      </div>
    </div>
  );
}
