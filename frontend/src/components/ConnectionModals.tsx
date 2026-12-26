/* Add-connection wizard + per-connection repo picker. Both post through the typed client
   (useAddConnection / useSetConnectionRepos); the repo allowlist is the FR-021–FR-026
   connection-scoping surface — a connection watches all repos by default, or exactly the
   selected subset. Styling mirrors the ScorecardMatrix modal (fixed backdrop + panel). */

import { useEffect, useMemo, useState, type ReactNode } from "react";

import { useToast } from "../app/state";
import { AccessWarningList, modeLabel } from "./AccessNotice";
import {
  ExistingAppForm,
  OneClickConnect,
  canonicalGitHubHost,
  newAppHref,
} from "./GitHubAppConnect";
import { Modal } from "./Modal";
import {
  useAccess,
  useAddConnection,
  useConnectionRepos,
  useProviders,
  useRemoveConnection,
  useReplaceCredential,
  useSetConnectionRepos,
  useSyncConnection,
  type ConnectionCard,
  type ConnectionPath,
  type NewConnectionBody,
  type RemoveConnectionResult,
} from "../lib/api";
import { pathForForm } from "../lib/connections";

// One line naming the advertised path a choice leads to and whether a real read-only run has
// been recorded for it (spec 013) — untested combinations are labeled, never implied.
function PathQualification({ paths, id }: { paths: ConnectionPath[] | undefined; id: string }) {
  const path = (paths ?? []).find((p) => p.id === id);
  if (!path) return null;
  return (
    <div data-testid="path-qualification" title={path.note} style={{ fontSize: 11, color: path.live_verified ? "var(--muted)" : "var(--warn)", margin: "0 0 10px" }}>
      {path.label} · {path.live_verified ? "verified against a live account" : "not verified against a live account"}
    </div>
  );
}

const labelStyle: React.CSSProperties = {
  fontSize: 10, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em",
  color: "var(--muted)", display: "block", marginBottom: 4,
};
const inputStyle: React.CSSProperties = {
  width: "100%", fontSize: 13, padding: "7px 10px", borderRadius: 6,
  border: "1px solid var(--border)", background: "var(--surface-2)", color: "var(--fg)",
  boxSizing: "border-box", fontFamily: "inherit",
};
const primaryBtn: React.CSSProperties = {
  fontSize: 12, fontWeight: 600, padding: "8px 15px", borderRadius: 6,
  border: "1px solid var(--fg)", background: "var(--fg)", color: "var(--bg)", cursor: "pointer",
};
const ghostBtn: React.CSSProperties = {
  fontSize: 12, fontWeight: 600, padding: "8px 13px", borderRadius: 6,
  border: "1px solid var(--border)", background: "transparent", color: "var(--fg-2)", cursor: "pointer",
};
const dangerBtn: React.CSSProperties = {
  fontSize: 12, fontWeight: 600, padding: "8px 13px", borderRadius: 6,
  border: "1px solid var(--warn)", background: "var(--warn)", color: "var(--bg)", cursor: "pointer",
};
// A boxed callout for the "an App is already registered — connecting reuses it" notice.
const calloutBox: React.CSSProperties = {
  border: "1px solid var(--border)", borderRadius: 8, padding: "10px 12px",
  margin: "2px 0 14px", fontSize: 11.5, color: "var(--fg-2)", lineHeight: 1.5,
  background: "var(--surface-2)",
};

// A small padlock shown to the right of private repos in the picker.
function Lock() {
  return (
    <svg
      width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"
      style={{ color: "var(--muted)", flex: "none" }}
      role="img" aria-label="Private repository"
    >
      <title>Private</title>
      <rect x="4" y="11" width="16" height="10" rx="2" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}

// GitHub wordmark glyph for the primary "Connect with GitHub" call to action.
function GitHubMark() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0016 8c0-4.42-3.58-8-8-8z" />
    </svg>
  );
}

// Confirm + remove a single connection (= one org). Works for any provider type. Dropping the
// connection drops its repos/findings/snapshots; audit entries are retained. For a GitHub-App
// connection the backend also uninstalls that org on GitHub and, when it's the App's LAST org,
// forgets the App and returns a delete-App deep link — surfaced in the "done" step.
export function RemoveConnectionModal({
  connectionId,
  connectionLabel,
  onClose,
  onRemoved,
}: {
  connectionId: string;
  connectionLabel: string;
  onClose: () => void;
  onRemoved?: () => void;
}) {
  const remove = useRemoveConnection();
  const { show } = useToast();
  const [result, setResult] = useState<RemoveConnectionResult | null>(null);

  function runRemove() {
    remove.mutate(connectionId, {
      onSuccess: (data) => {
        show(`Removed · ${connectionLabel}`);
        onRemoved?.();
        // Only linger on a "one step left on GitHub" wrap-up when there's actually a link to
        // hand over; otherwise the removal is complete, so close straight away.
        if (data?.delete_app_url || data?.uninstall_url) setResult(data);
        else onClose();
      },
      onError: (e: unknown) =>
        show(e instanceof Error ? e.message : "Could not remove the connection", "error"),
    });
  }

  // "Done" step: the connection is already gone; surface the remaining GitHub deep link(s).
  if (result) {
    return (
      <Modal onClose={onClose} label={`Removed connection ${connectionLabel}`} width={420}>
        <div style={{ fontSize: 15, fontWeight: 700, marginBottom: 8 }}>
          Removed “{connectionLabel}” — one step left on GitHub.
        </div>
        {result.app_forgotten && result.delete_app_url && (
          <>
            <p style={{ margin: "0 0 10px", fontSize: 12.5, color: "var(--fg-2)", lineHeight: 1.55 }}>
              That was the last org on this App, so Hangar uninstalled it and discarded its stored
              key. <strong>The App itself still exists on GitHub</strong> until you delete it — GitHub
              has no delete-App API, and its name stays taken while it exists. Delete it here, or
              keep it and reconnect later with <em>Use an existing Hangar App</em> (a new private key
              from its settings page):
            </p>
            <a
              href={result.delete_app_url}
              target="_blank"
              rel="noreferrer"
              style={{ ...dangerBtn, display: "inline-block", textDecoration: "none" }}
            >
              Delete the App on GitHub ↗
            </a>
          </>
        )}
        {result.uninstall_url && (
          <p style={{ margin: "12px 0 0", fontSize: 12.5, color: "var(--fg-2)", lineHeight: 1.55 }}>
            Couldn’t auto-uninstall this org’s installation —{" "}
            <a href={result.uninstall_url} target="_blank" rel="noreferrer" style={{ color: "var(--warn)" }}>
              finish uninstalling {result.org ?? "it"} on GitHub ↗
            </a>
            .
          </p>
        )}
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 16 }}>
          <button style={primaryBtn} onClick={onClose}>
            Done
          </button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal onClose={onClose} label={`Remove connection ${connectionLabel}`} width={420}>
      <div style={{ fontSize: 15, fontWeight: 700, marginBottom: 8 }}>
        Remove “{connectionLabel}”?
      </div>
      <p style={{ margin: "0 0 16px", fontSize: 12.5, color: "var(--fg-2)", lineHeight: 1.55 }}>
        Drops this connection and its repos, findings &amp; snapshots. Audit entries are kept.
        For a GitHub App, this also uninstalls this org on GitHub; if it’s the App’s last org,
        Hangar forgets the App’s key. The App stays on GitHub until you delete it there (Hangar
        hands you the link) or reuse it later with “Use an existing Hangar App”.
      </p>
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
        <button style={ghostBtn} onClick={onClose} disabled={remove.isPending}>
          Cancel
        </button>
        <button
          style={{ ...dangerBtn, opacity: remove.isPending ? 0.5 : 1 }}
          onClick={runRemove}
          disabled={remove.isPending}
        >
          {remove.isPending ? "Removing…" : "Remove"}
        </button>
      </div>
    </Modal>
  );
}

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div style={{ marginBottom: 13 }}>
      <label style={labelStyle}>{label}</label>
      {children}
      {hint && <div style={{ fontSize: 10.5, color: "var(--muted)", marginTop: 3 }}>{hint}</div>}
    </div>
  );
}

// ---- Add connection ----------------------------------------------------------------
export function AddConnectionModal({
  onClose,
  onAdded,
}: {
  onClose: () => void;
  onAdded: (card: ConnectionCard) => void;
}) {
  const add = useAddConnection();
  const { show } = useToast();
  const providers = useProviders();
  const [providerType, setProviderType] = useState<"github" | "gitea">("github");
  const [label, setLabel] = useState("");
  const [owner, setOwner] = useState("");
  const [authMethod, setAuthMethod] = useState<"pat" | "reuse" | "app">("pat");
  const [credential, setCredential] = useState("");
  const [copyFrom, setCopyFrom] = useState("");
  const [appId, setAppId] = useState("");
  const [installationId, setInstallationId] = useState("");
  const [writable, setWritable] = useState(false);
  // "Use an existing Hangar App" (an App on GitHub Hangar holds no key for, e.g. after a reinstall).
  const [useExisting, setUseExisting] = useState(false);
  // The connection's browser host. For GitHub it's github.com by default (an enterprise host
  // for GHES/GHEC) and feeds the one-click "Connect with GitHub" start URL; for self-hosted
  // Gitea it's the REQUIRED instance URL. Both flow through to the connection's base_url.
  const [host, setHost] = useState("https://github.com");

  // Existing same-provider connections whose stored credential we can reuse (so a PAT
  // spanning several orgs isn't pasted again).
  const reusable = (providers.data?.connections ?? []).filter(
    (c) => c.provider_type === providerType && c.has_credential,
  );

  // Keep the auth method valid as the provider changes (no reuse target, App is GitHub-only),
  // and swap the host default so a Gitea connection never inherits the github.com placeholder.
  useEffect(() => {
    if (authMethod === "reuse" && reusable.length === 0) setAuthMethod("pat");
    if (authMethod === "app" && providerType !== "github") setAuthMethod("pat");
    if (providerType === "gitea") setHost((h) => (h === "https://github.com" ? "" : h));
    if (providerType === "github") setHost((h) => (h === "" ? "https://github.com" : h));
  }, [authMethod, reusable.length, providerType]);

  // Note when an App is already registered for the entered host — connecting reuses it.
  // Hosts compare in the backend's one spelling (case, default port, trailing slash).
  const normHost = canonicalGitHubHost(host);
  const registration = normHost
    ? (providers.data?.app_registrations ?? []).find((r) => canonicalGitHubHost(r.base_url) === normHost)
    : undefined;

  // Owner defaults to the label suffix (gh:my-org → my-org), mirroring the backend.
  const derivedOwner = owner.trim() || (label.includes(":") ? label.split(":").pop()! : label).trim();

  // Whether this submission carries a credential by its chosen method.
  const hasCredential =
    authMethod === "reuse" ? copyFrom.length > 0 : credential.trim().length > 0;
  const writableNeedsCred = writable && !hasCredential;
  const reuseNeedsSource = authMethod === "reuse" && !copyFrom;
  // A self-hosted Gitea connection has no default host — its instance URL is required.
  const trimmedHost = host.trim();
  const giteaNeedsHost = providerType === "gitea" && !/^https?:\/\/.+/.test(trimmedHost);
  // Spec 003: a live connection always needs a credential, and storing one needs a usable
  // encryption key — the server refuses both; the dialog says so before submit.
  const access = useAccess();
  const posture = access.data;
  const cannotStore = posture ? !posture.encryption.can_store : false;
  const needsCred = !hasCredential;
  const canSubmit =
    label.trim().length > 0 &&
    !needsCred &&
    !cannotStore &&
    !writableNeedsCred &&
    !reuseNeedsSource &&
    !giteaNeedsHost &&
    !add.isPending;

  function submit() {
    if (!canSubmit) return;
    const body: NewConnectionBody = {
      provider_type: providerType,
      label: label.trim(),
      // Scope is a cosmetic card label, derived from owner (no separate field).
      scope: `${providerType === "gitea" ? "user" : "org"} · ${derivedOwner}`,
      owner: derivedOwner || undefined,
      credential: authMethod === "reuse" ? undefined : credential.trim() || undefined,
      copy_credential_from: authMethod === "reuse" ? copyFrom : undefined,
      app_id: authMethod === "app" ? appId.trim() || undefined : undefined,
      installation_id:
        authMethod === "app" && installationId.trim() ? Number(installationId.trim()) : undefined,
      // Gitea always sends its instance URL; GitHub only sends a non-default enterprise host
      // (github.com is the backend default).
      base_url:
        providerType === "gitea"
          ? trimmedHost || undefined
          : trimmedHost && trimmedHost !== "https://github.com"
            ? trimmedHost
            : undefined,
      writable,
    };
    add.mutate(body, {
      onSuccess: ({ data }) => {
        show(`Connected ${data.label}`);
        onAdded(data);
      },
      onError: (e: unknown) => show(e instanceof Error ? e.message : "Could not add connection", "error"),
    });
  }

  return (
    <Modal onClose={onClose} label="Add connection">
      <div style={{ fontSize: 16, fontWeight: 700, marginBottom: 4 }}>Add connection</div>
      <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 16px" }}>
        {providerType === "gitea"
          ? "Connect a self-hosted Gitea instance with a scoped access token. Hangar reads over its API and, when writable, opens fix PRs."
          : "Connect a GitHub org in two clicks below — Hangar creates a GitHub App and installs it, no tokens to copy. Or enter a credential manually."}
      </p>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        <Field label="Provider">
          <select style={inputStyle} value={providerType} onChange={(e) => setProviderType(e.target.value as "github" | "gitea")}>
            <option value="github">GitHub</option>
            <option value="gitea">Gitea</option>
          </select>
        </Field>
        <Field label="Label" hint="Display name for this connection.">
          <input style={inputStyle} placeholder="gh:my-org" value={label} onChange={(e) => setLabel(e.target.value)} />
        </Field>
      </div>

      {providerType === "github" && (
        <>
          <Field
            label="GitHub host"
            hint="github.com, or an enterprise host — https://ghe.example.com (GHES) or https://acme.ghe.com (GHEC)."
          >
            <input
              style={inputStyle}
              placeholder="https://github.com"
              value={host}
              onChange={(e) => setHost(e.target.value)}
            />
          </Field>

          <PathQualification paths={providers.data?.connection_paths} id={pathForForm("github", host, "one-click")} />
          {useExisting ? (
            <ExistingAppForm
              host={host.trim() || "https://github.com"}
              writable={writable}
              onCancel={() => setUseExisting(false)}
            />
          ) : registration ? (
            <a
              // Hangar already holds an App for this host: straight to GitHub's install page.
              // Least privilege (spec 013): read-only unless "Writable" below is ticked.
              href={newAppHref(host.trim() || "https://github.com", writable)}
              style={{
                display: "flex", alignItems: "center", justifyContent: "center", gap: 9,
                fontSize: 13, fontWeight: 600, padding: "10px 15px", borderRadius: 6,
                border: "1px solid var(--fg)", background: "var(--fg)", color: "var(--bg)",
                textDecoration: "none", marginTop: 2,
              }}
            >
              <GitHubMark /> Connect with GitHub
            </a>
          ) : (
            <OneClickConnect
              host={normHost ?? (host.trim() || "https://github.com")}
              writable={writable}
              onUseExisting={() => setUseExisting(true)}
            >
              <GitHubMark /> Connect with GitHub
            </OneClickConnect>
          )}
          {!useExisting && (
            <p style={{ fontSize: 11, color: "var(--muted)", margin: "7px 0 0" }}>
              {registration
                ? "Lost this App's key, or want a different App (allowed while no connection uses this one)?"
                : "A Hangar App already on GitHub (from an earlier install)?"}{" "}
              <button
                type="button"
                onClick={() => setUseExisting(true)}
                style={{ background: "none", border: "none", padding: 0, color: "inherit", textDecoration: "underline", cursor: "pointer", fontSize: "inherit", fontFamily: "inherit" }}
              >
                Use an existing Hangar App
              </button>
            </p>
          )}
          <p style={{ fontSize: 11, color: "var(--muted)", margin: "7px 0 14px" }}>
            You’ll approve which org and repos on GitHub. The App is{" "}
            <strong>{writable ? "writable — it can open fix PRs" : "read-only"}</strong>
            {writable ? "" : " unless you tick Writable below first"}. Returns here when done —
            nothing to paste.
          </p>

          {registration && (
            <div style={calloutBox}>
              An App (<span className="mono">{registration.slug}</span>) is already registered for{" "}
              <span className="mono">{registration.base_url}</span> — connecting reuses it. To
              retire it, remove its last remaining org from the Providers list; the final removal
              uninstalls it and gives you a link to delete the App on GitHub.
            </div>
          )}

          <div style={{ display: "flex", alignItems: "center", gap: 10, margin: "0 0 14px" }}>
            <span style={{ flex: 1, height: 1, background: "var(--border)" }} />
            <span style={{ fontSize: 10.5, color: "var(--muted)", textTransform: "uppercase", letterSpacing: "0.05em" }}>
              or enter a credential manually
            </span>
            <span style={{ flex: 1, height: 1, background: "var(--border)" }} />
          </div>
        </>
      )}

      {providerType === "gitea" && (
        <Field
          label="Gitea instance URL"
          hint="Your self-hosted instance, e.g. https://gitea.example.com."
        >
          <input
            style={inputStyle}
            placeholder="https://gitea.example.com"
            value={host}
            onChange={(e) => setHost(e.target.value)}
            aria-invalid={giteaNeedsHost}
          />
        </Field>
      )}

      <Field
        label="Owner (org / user)"
        hint={`The ${providerType === "gitea" ? "Gitea" : "GitHub"} org or user whose repos to watch. Defaults to the part after “:” in the label.`}
      >
        <input style={inputStyle} placeholder={derivedOwner || "my-org"} value={owner} onChange={(e) => setOwner(e.target.value)} />
      </Field>

      <PathQualification
        paths={providers.data?.connection_paths}
        id={pathForForm(providerType, host, authMethod === "app" ? "app" : "pat")}
      />
      <Field label="Authentication">
        <select style={inputStyle} value={authMethod} onChange={(e) => setAuthMethod(e.target.value as "pat" | "reuse" | "app")}>
          <option value="pat">Personal access token</option>
          {reusable.length > 0 && <option value="reuse">Reuse another connection’s credential</option>}
          {providerType === "github" && <option value="app">GitHub App</option>}
        </select>
      </Field>

      {authMethod === "pat" && (
        <Field label={providerType === "gitea" ? "Access token" : "Personal access token (PAT)"}>
          <textarea
            style={{ ...inputStyle, minHeight: 56, resize: "vertical" }}
            placeholder="ghp_…"
            value={credential}
            onChange={(e) => setCredential(e.target.value)}
          />
        </Field>
      )}

      {authMethod === "reuse" && (
        <Field label="Reuse credential from">
          <select style={inputStyle} value={copyFrom} onChange={(e) => setCopyFrom(e.target.value)}>
            <option value="">Select a connection…</option>
            {reusable.map((c) => (
              <option key={c.id} value={c.id}>{c.label}</option>
            ))}
          </select>
        </Field>
      )}

      {authMethod === "app" && (
        <>
          <Field label="App private-key PEM">
            <textarea
              style={{ ...inputStyle, minHeight: 56, resize: "vertical" }}
              placeholder="-----BEGIN PRIVATE KEY-----"
              value={credential}
              onChange={(e) => setCredential(e.target.value)}
            />
          </Field>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Field label="App ID">
              <input style={inputStyle} placeholder="123456" value={appId} onChange={(e) => setAppId(e.target.value)} />
            </Field>
            <Field label="Installation ID">
              <input style={inputStyle} placeholder="7654321" inputMode="numeric" value={installationId} onChange={(e) => setInstallationId(e.target.value)} />
            </Field>
          </div>
          <p style={{ fontSize: 11, color: "var(--muted)", margin: "-4px 0 12px" }}>
            From the GitHub App you created: the <strong>App ID</strong> is on the App’s
            settings page; the <strong>Installation ID</strong> is the number in the URL after
            you install it (<span className="mono">…/installations/&lt;id&gt;</span>).
          </p>
        </>
      )}

      <label style={{ display: "flex", alignItems: "flex-start", gap: 9, fontSize: 13, margin: "4px 0 6px", cursor: "pointer" }}>
        <input type="checkbox" checked={writable} onChange={(e) => setWritable(e.target.checked)} style={{ marginTop: 2 }} />
        <span>
          Writable — allow Hangar to open fix PRs
          <br />
          <span style={{ color: "var(--muted)" }}>(least-privilege: off by default)</span>
        </span>
      </label>
      {needsCred && (
        <div style={{ fontSize: 11, color: "var(--warn)", marginBottom: 8 }}>
          A connection requires a credential — Hangar never serves sample data for a live
          connection.
        </div>
      )}

      {posture && (
        <div
          aria-label="Access before connecting"
          style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "8px 10px", margin: "8px 0", fontSize: 11 }}
        >
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            Access: {modeLabel(posture.mode)} · credentials encrypted:{" "}
            {posture.encryption.can_store ? "yes" : "no"}
          </div>
          {cannotStore && (
            <div style={{ color: "var(--warn)", marginBottom: 4 }}>
              Cannot store credentials: set a valid HANGAR_SECRET_KEY and restart Hangar.
            </div>
          )}
          {(posture.ignored ?? []).length > 0 && (
            <div style={{ color: "var(--warn)", marginBottom: 4 }}>
              Not enforced in this mode: <span className="mono">{posture.ignored.join(", ")}</span>
            </div>
          )}
          <AccessWarningList posture={posture} />
        </div>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 14 }}>
        <button style={ghostBtn} onClick={onClose} disabled={add.isPending}>Cancel</button>
        <button style={{ ...primaryBtn, opacity: canSubmit ? 1 : 0.5, cursor: canSubmit ? "pointer" : "default" }} onClick={submit} disabled={!canSubmit}>
          {add.isPending ? "Connecting…" : "Add connection"}
        </button>
      </div>
    </Modal>
  );
}

// ---- Repo picker -------------------------------------------------------------------
export function RepoPickerModal({
  connectionId,
  connectionLabel,
  onClose,
}: {
  connectionId: string;
  connectionLabel: string;
  onClose: () => void;
}) {
  const { data, isLoading, isError, error } = useConnectionRepos(connectionId, true);
  const save = useSetConnectionRepos(connectionId);
  const sync = useSyncConnection();
  const { show } = useToast();

  const [watchAll, setWatchAll] = useState(true);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState("");

  // Seed local state once the live repo list arrives.
  useEffect(() => {
    if (!data) return;
    setWatchAll(data.watching_all ?? true);
    setSelected(new Set(data.selected ?? (data.available ?? []).map((r) => r.name)));
  }, [data]);

  const available = useMemo(() => data?.available ?? [], [data]);
  const visible = useMemo(
    () => available.filter((r) => r.name.toLowerCase().includes(filter.toLowerCase())),
    [available, filter],
  );

  function toggle(repo: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(repo)) next.delete(repo);
      else next.add(repo);
      return next;
    });
  }

  function commit() {
    const repos = watchAll ? null : [...selected];
    save.mutate(repos, {
      onSuccess: () => {
        show(
          repos === null
            ? "Watching all repos"
            : repos.length === 0
              ? "Watching no repos — nothing will be polled"
              : `Watching ${repos.length} repo${repos.length === 1 ? "" : "s"}`,
        );
        // Re-interrogate so the newly-watched repos populate the count now instead of
        // waiting for the next poll cycle — the same reason we auto-refresh right after a
        // connection is added. Fire-and-forget; the sync invalidates the list on success.
        sync.mutate(connectionId);
      },
      onError: (e: unknown) => show(e instanceof Error ? e.message : "Could not update selection", "error"),
    });
    onClose();
  }

  const selectedCount = watchAll ? available.length : selected.size;

  return (
    <Modal onClose={onClose} label={`Manage repos for ${connectionLabel}`}>
      <div style={{ fontSize: 16, fontWeight: 700, marginBottom: 4 }}>
        Repos — <span className="mono">{connectionLabel}</span>
      </div>
      <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 14px" }}>
        Choose which repos this connection watches. “All” includes repos that appear later; a
        selection is fixed; none watches nothing. De-selected repos are never polled and leave
        the dashboard (audit history stays).
      </p>

      <label style={{ display: "flex", alignItems: "center", gap: 9, fontSize: 13, marginBottom: 12, cursor: "pointer" }}>
        <input type="checkbox" checked={watchAll} onChange={(e) => setWatchAll(e.target.checked)} />
        Watch all repos (no filter)
      </label>

      {isLoading && <div style={{ fontSize: 13, color: "var(--muted)", padding: "18px 0" }}>Loading repos…</div>}
      {isError && (
        <div style={{ fontSize: 13, color: "var(--warn)", padding: "12px 0" }}>
          {error instanceof Error ? error.message : "Could not list repos."}
        </div>
      )}

      {!isLoading && !isError && (
        <>
          <input
            style={{ ...inputStyle, marginBottom: 8, opacity: watchAll ? 0.5 : 1 }}
            placeholder={`Filter ${available.length} repos…`}
            value={filter}
            disabled={watchAll}
            onChange={(e) => setFilter(e.target.value)}
          />
          <div style={{ border: "1px solid var(--border)", borderRadius: 8, maxHeight: 280, overflowY: "auto", opacity: watchAll ? 0.5 : 1 }}>
            {visible.length === 0 && (
              <div style={{ fontSize: 12, color: "var(--muted)", padding: "14px 12px" }}>
                {available.length === 0 ? "No repos visible to this credential." : "No matches."}
              </div>
            )}
            {visible.map((repo) => (
              <label
                key={repo.name}
                style={{
                  display: "flex", alignItems: "center", gap: 9, fontSize: 13, padding: "7px 12px",
                  borderBottom: "1px solid var(--border)", cursor: watchAll ? "default" : "pointer",
                }}
              >
                <input
                  type="checkbox"
                  disabled={watchAll}
                  checked={watchAll || selected.has(repo.name)}
                  onChange={() => toggle(repo.name)}
                />
                <span className="mono">{repo.name}</span>
                {repo.private && <Lock />}
              </label>
            ))}
          </div>
        </>
      )}

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 16 }}>
        <span style={{ fontSize: 11, color: "var(--muted)" }}>
          {watchAll ? "Watching all" : selectedCount === 0 ? "Watching none — nothing will be polled" : `${selectedCount} selected`}
        </span>
        <div style={{ display: "flex", gap: 8 }}>
          <button style={ghostBtn} onClick={onClose} disabled={save.isPending}>Cancel</button>
          <button
            style={{ ...primaryBtn, opacity: save.isPending ? 0.5 : 1 }}
            onClick={commit}
            disabled={save.isPending || isLoading || isError}
          >
            {save.isPending ? "Saving…" : "Save selection"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

// ---- Replace credential -------------------------------------------------------------
// The recovery for a token the provider rejected (spec 013): PUT /providers/{id}/credential.
export function ReplaceCredentialModal({
  connectionId,
  connectionLabel,
  onClose,
}: {
  connectionId: string;
  connectionLabel: string;
  onClose: () => void;
}) {
  const replace = useReplaceCredential(connectionId);
  const sync = useSyncConnection();
  const { show } = useToast();
  const [credential, setCredential] = useState("");
  const canSave = credential.trim().length > 0 && !replace.isPending;

  function save() {
    if (!canSave) return;
    replace.mutate(credential.trim(), {
      onSuccess: () => {
        show(`Credential replaced · ${connectionLabel}`);
        sync.mutate(connectionId);
        onClose();
      },
      onError: (e: unknown) => show(e instanceof Error ? e.message : "Could not replace the credential", "error"),
    });
  }

  return (
    <Modal onClose={onClose} label={`Replace credential for ${connectionLabel}`}>
      <div style={{ fontSize: 16, fontWeight: 700, marginBottom: 4 }}>
        Replace credential — <span className="mono">{connectionLabel}</span>
      </div>
      <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 14px" }}>
        The provider rejected the stored credential. Paste a new token (or App private key); it
        is encrypted at rest and never shown again. The connection keeps its repos and history.
      </p>
      <Field label="New credential">
        <textarea
          aria-label="New credential"
          style={{ ...inputStyle, minHeight: 56, resize: "vertical" }}
          value={credential}
          onChange={(e) => setCredential(e.target.value)}
        />
      </Field>
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 14 }}>
        <button style={ghostBtn} onClick={onClose} disabled={replace.isPending}>Cancel</button>
        <button style={{ ...primaryBtn, opacity: canSave ? 1 : 0.5 }} onClick={save} disabled={!canSave}>
          {replace.isPending ? "Saving…" : "Replace credential"}
        </button>
      </div>
    </Modal>
  );
}
