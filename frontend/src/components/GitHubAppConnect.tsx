/* One-click "Connect with GitHub" when an App may already exist on GitHub.

   GitHub App names are unique across a whole GitHub host. A Hangar install whose database was
   wiped, or that forgot its App when its last connection was removed, leaves that App on GitHub,
   and the next install's manifest is then refused by name. Two pieces keep that honest:

   - OneClickConnect asks the backend preflight first. It shows the App name the manifest will
     propose (GitHub lets the operator edit it), says when GitHub already shows a public App with
     that name or with the old default name, and offers the alternatives instead of a redirect
     into a guaranteed failure. A 404 is never presented as "the name is free": private Apps are
     hidden from anonymous reads.
   - ExistingAppForm is the supported "Use an existing Hangar App" path: the operator generates a
     new private key for the App on GitHub and hands it over. Hangar verifies it and continues to
     GitHub's install page, just like reusing an App it already holds. */

import { useState, type CSSProperties, type ReactNode } from "react";

import {
  docsUrl,
  useAppPreflight,
  useUseExistingApp,
  type AppNameCheck,
  type AppPreflight,
} from "../lib/api";

const note: CSSProperties = { fontSize: 11.5, color: "var(--fg-2)", lineHeight: 1.5, margin: "0 0 8px" };
const warnBox: CSSProperties = {
  border: "1px solid var(--warn)", borderRadius: 8, padding: "10px 12px", margin: "0 0 10px",
  fontSize: 11.5, color: "var(--fg-2)", lineHeight: 1.5,
};
const panel: CSSProperties = {
  border: "1px solid var(--border)", borderRadius: 8, padding: "12px 13px", margin: "8px 0 14px",
  background: "var(--surface-2)",
};
const input: CSSProperties = {
  width: "100%", fontSize: 13, padding: "7px 10px", borderRadius: 6,
  border: "1px solid var(--border)", background: "var(--surface)", color: "var(--fg)",
  boxSizing: "border-box", fontFamily: "inherit",
};
const label: CSSProperties = {
  fontSize: 10, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em",
  color: "var(--muted)", display: "block", marginBottom: 4,
};
const primaryLink: CSSProperties = {
  display: "flex", alignItems: "center", justifyContent: "center", gap: 9,
  fontSize: 13, fontWeight: 600, padding: "10px 15px", borderRadius: 6,
  border: "1px solid var(--fg)", background: "var(--fg)", color: "var(--bg)",
  textDecoration: "none", cursor: "pointer", width: "100%", fontFamily: "inherit",
};
const smallBtn: CSSProperties = {
  fontSize: 12, fontWeight: 600, padding: "7px 12px", borderRadius: 6,
  border: "1px solid var(--border)", background: "transparent", color: "var(--fg-2)", cursor: "pointer",
};
const linkBtn: CSSProperties = {
  background: "none", border: "none", padding: 0, color: "var(--accent, var(--fg))",
  textDecoration: "underline", cursor: "pointer", fontSize: "inherit", fontFamily: "inherit",
};

/** Docs anchor for the "an App already exists on GitHub" recovery. */
export const EXISTING_APP_DOC = "docs/connecting.md#when-a-github-app-already-exists";

/** A typed GitHub host in the one spelling the backend uses (lower-case scheme and host, no
    default port, no trailing slash), or null when it is not a plain http(s) URL. Anything put
    into an href from what the operator typed goes through this first: a `javascript:` (or any
    other) scheme, credentials, a query or a fragment never reach a link. */
export function canonicalGitHubHost(host: string): string | null {
  let url: URL;
  try {
    url = new URL(host.trim() || "https://github.com");
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  if (!url.hostname || url.username || url.password || url.search || url.hash) return null;
  return `${url.protocol}//${url.host}${url.pathname.replace(/\/+$/, "")}`;
}

// A public App slug as GitHub forms it (lower-case letters, digits, hyphens).
const SLUG_RE = /^[a-z0-9][a-z0-9-]*$/;

/** Where the operator finds the App's settings, built only from validated parts. */
export function appSettingsLink(host: string, app: string): string {
  const web = canonicalGitHubHost(host) ?? "https://github.com";
  const slug = app.trim().toLowerCase();
  return SLUG_RE.test(slug) && !/^\d+$/.test(slug)
    ? `${web}/settings/apps/${encodeURIComponent(slug)}`
    : `${web}/settings/apps`;
}

export function newAppHref(host: string, writable: boolean, name?: string): string {
  const base = `/api/v1/providers/github/app/new?base_url=${encodeURIComponent(host)}&writable=${writable ? "true" : "false"}`;
  return name ? `${base}&name=${encodeURIComponent(name)}` : base;
}

function errorText(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback;
}

function NameCheckNote({ check, legacy }: { check: AppNameCheck; legacy?: AppNameCheck | null }) {
  return (
    <>
      {check.status === "public_app_exists" && (
        <div role="alert" style={warnBox}>
          GitHub already has a public App named <strong>{check.name}</strong>
          {check.app_url && (
            <>
              {" "}(<a href={check.app_url} target="_blank" rel="noreferrer">view it ↗</a>)
            </>
          )}
          . App names are unique on GitHub, so it will refuse this one. Choose another name below,
          or, if that App is yours, use it instead.
        </div>
      )}
      {legacy?.status === "public_app_exists" && (
        <div role="alert" style={warnBox}>
          An App with the name earlier Hangar versions used, <strong>{legacy.name}</strong>, exists
          on GitHub
          {legacy.app_url && (
            <>
              {" "}(<a href={legacy.app_url} target="_blank" rel="noreferrer">view it ↗</a>)
            </>
          )}
          . If an earlier install of this Hangar created it, use it instead of creating another.
        </div>
      )}
      {check.status === "no_public_app" && (
        <p style={note}>
          GitHub shows no public App with this name. It hides private Apps, though, so Hangar
          cannot see one an earlier install may have left: if you had one, use it instead.
        </p>
      )}
      {check.status === "unchecked" && (
        <p style={note}>Hangar couldn’t ask GitHub whether this name is taken.</p>
      )}
    </>
  );
}

/** "Connect with GitHub" for a host Hangar holds no App for: preflight, then GitHub. */
export function OneClickConnect({
  host,
  writable,
  onUseExisting,
  children,
}: {
  host: string;
  writable: boolean;
  onUseExisting: () => void;
  children?: ReactNode; // the button's contents (icon + label)
}) {
  const preflight = useAppPreflight();
  const [result, setResult] = useState<AppPreflight | null>(null);
  const [name, setName] = useState("");

  function check(custom?: string) {
    preflight.mutate(
      { baseUrl: host, name: custom || undefined },
      {
        onSuccess: (data) => {
          setResult(data);
          setName(data.app_name);
        },
      },
    );
  }

  if (!result || canonicalGitHubHost(result.base_url) !== canonicalGitHubHost(host)) {
    return (
      <>
        <button type="button" style={primaryLink} onClick={() => check()} disabled={preflight.isPending}>
          {preflight.isPending ? "Checking GitHub…" : children}
        </button>
        {preflight.isError && (
          <p role="alert" style={{ ...note, color: "var(--warn)", marginTop: 6 }}>
            {errorText(preflight.error, "Couldn’t prepare the GitHub App")}
          </p>
        )}
      </>
    );
  }

  // The link always carries the name the preview showed, so what GitHub receives is exactly what
  // was checked; an edited name must be checked before it can be used.
  const edited = name.trim() !== result.app_name;
  const blocked = result.name_check.status === "public_app_exists";
  return (
    <div style={panel} data-testid="app-preflight">
      <p style={note}>
        Hangar will ask GitHub to create an App named <strong className="mono">{result.app_name}</strong>{" "}
        on <span className="mono">{result.base_url}</span>. You can still edit the name on GitHub’s
        page before you create it.
      </p>
      <NameCheckNote check={result.name_check} legacy={result.legacy_name_check} />
      {!result.can_store && (
        <div role="alert" style={warnBox}>
          Hangar has no usable <span className="mono">HANGAR_SECRET_KEY</span>, so it could not store
          the App’s key. Set one and restart before connecting.
        </div>
      )}
      <label style={label} htmlFor="gh-app-name">App name</label>
      <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
        <input
          id="gh-app-name"
          style={input}
          maxLength={34}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <button type="button" style={smallBtn} onClick={() => check(name.trim())} disabled={preflight.isPending || !name.trim()}>
          Check name
        </button>
      </div>
      {result.can_store && !blocked && !edited && (
        <a href={newAppHref(result.base_url, writable, result.app_name)} style={primaryLink}>
          Continue to GitHub
        </a>
      )}
      {edited && <p style={note}>Check the new name before continuing.</p>}
      <p style={{ ...note, marginTop: 10, marginBottom: 0 }}>
        Already have a Hangar App on GitHub?{" "}
        <button type="button" style={linkBtn} onClick={onUseExisting}>
          Use an existing Hangar App
        </button>{" "}
        ·{" "}
        <a href={docsUrl(EXISTING_APP_DOC)} target="_blank" rel="noreferrer">
          how this works ↗
        </a>
      </p>
    </div>
  );
}

/** "Use an existing Hangar App": verify a fresh private key, store it, continue to install. */
export function ExistingAppForm({
  host,
  writable,
  onCancel,
}: {
  host: string;
  writable: boolean;
  onCancel: () => void;
}) {
  const adopt = useUseExistingApp();
  const [app, setApp] = useState("");
  const [key, setKey] = useState("");
  // Sent as typed (the backend validates and canonicalizes it); never put into a link.
  const web = (host.trim() || "https://github.com").replace(/\/+$/, "");
  const settingsLink = appSettingsLink(host, app);

  async function readFile(file: File | undefined) {
    if (file) setKey(await file.text());
  }

  const r = adopt.data;
  if (r) {
    const reads = r.missing_permissions.filter((m) => !m.for_writes);
    const writes = r.missing_permissions.filter((m) => m.for_writes);
    return (
      <div style={panel} data-testid="existing-app-verified">
        <p style={note}>
          Verified <strong>{r.name}</strong> (<span className="mono">{r.slug}</span>, App ID{" "}
          {r.app_id}
          {r.owner ? `, owned by ${r.owner}` : ""}). Its new key is stored encrypted
          {r.replaced_key ? ", replacing the one Hangar held" : ""}.
          {r.replaced_app && (
            <>
              {" "}It replaces <span className="mono">{r.replaced_app.slug}</span>, which no
              connection used.
            </>
          )}
          {(r.rekeyed_connections ?? []).length > 0 && (
            <>
              {" "}
              {(r.rekeyed_connections ?? []).length === 1 ? "The connection" : "Every connection"} that used
              this App ({(r.rekeyed_connections ?? []).join(", ")}) now uses the new key.
            </>
          )}
        </p>
        {r.missing_permissions.length === 0 ? (
          <p style={note}>It has every permission Hangar needs{writable ? ", writes included" : ""}.</p>
        ) : (
          <div role="alert" style={warnBox}>
            {reads.length > 0 && (
              <div>
                Missing for checks (those checks show <em>unknown</em> until granted):{" "}
                {reads.map((m) => `${m.permission}: ${m.needed}`).join(", ")}.
              </div>
            )}
            {writes.length > 0 && (
              <div>
                Missing for writes (the connection stays read-only until granted):{" "}
                {writes.map((m) => `${m.permission}: ${m.needed}`).join(", ")}.
              </div>
            )}
            <a href={`${r.settings_url}/permissions`} target="_blank" rel="noreferrer">
              Edit the App’s permissions on GitHub ↗
            </a>
          </div>
        )}
        <p style={note}>
          GitHub returns you here through the App’s <strong>Setup URL</strong>. If this App was made
          by another Hangar address, set it to <span className="mono">{r.expected_setup_url}</span>{" "}
          in its{" "}
          <a href={r.settings_url} target="_blank" rel="noreferrer">
            General settings ↗
          </a>{" "}
          first. No Hangar connection uses its older private keys any more, so you can delete
          them there.
        </p>
        <a href={r.install_url} style={primaryLink}>
          Continue to install on GitHub
        </a>
      </div>
    );
  }

  return (
    <div style={panel} data-testid="existing-app-form">
      <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 6 }}>Use an existing Hangar App</div>
      <ol style={{ ...note, paddingLeft: 18 }}>
        <li>
          Open the App’s settings on GitHub (
          <a href={settingsLink} target="_blank" rel="noreferrer">
            your GitHub Apps ↗
          </a>
          ; an organization’s Apps are under its Settings → Developer settings).
        </li>
        <li>
          Under <strong>Private keys</strong>, choose <strong>Generate a private key</strong>. GitHub
          downloads a <span className="mono">.pem</span> file.
        </li>
        <li>Enter the App ID shown at the top of that page, and choose or paste the key.</li>
      </ol>
      <label style={label} htmlFor="existing-app-id">App ID (or a public App’s slug)</label>
      <input
        id="existing-app-id"
        style={{ ...input, marginBottom: 10 }}
        placeholder="123456"
        value={app}
        onChange={(e) => setApp(e.target.value)}
      />
      <label style={label} htmlFor="existing-app-key">Private key</label>
      <input
        aria-label="Private key file"
        type="file"
        accept=".pem,application/x-pem-file,text/plain"
        style={{ fontSize: 12, marginBottom: 6 }}
        onChange={(e) => void readFile(e.target.files?.[0])}
      />
      <textarea
        id="existing-app-key"
        style={{ ...input, minHeight: 76, fontFamily: "var(--font-mono, monospace)", fontSize: 11 }}
        placeholder="-----BEGIN RSA PRIVATE KEY-----"
        value={key}
        onChange={(e) => setKey(e.target.value)}
      />
      <p style={{ ...note, marginTop: 6 }}>
        Hangar checks the key with GitHub, stores it encrypted, then sends you to install the App.
        It is {writable ? "writable" : "read-only"}, as ticked below.
      </p>
      {adopt.isError && (
        <p role="alert" style={{ ...note, color: "var(--warn)" }}>
          {errorText(adopt.error, "Couldn’t verify the App")}
        </p>
      )}
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
        <button type="button" style={smallBtn} onClick={onCancel}>
          Cancel
        </button>
        <button
          type="button"
          style={{ ...smallBtn, background: "var(--fg)", color: "var(--bg)", borderColor: "var(--fg)" }}
          disabled={!app.trim() || !key.trim() || adopt.isPending}
          onClick={() =>
            adopt.mutate({ base_url: web, app: app.trim(), private_key: key, writable })
          }
        >
          {adopt.isPending ? "Verifying…" : "Verify and continue"}
        </button>
      </div>
    </div>
  );
}
