/* OIDC sign-in screen. Shown by the AuthGate only in oidc mode when there is no session.
   "Sign in" is a full navigation (not a fetch) to /auth/login, which 302s to the IdP. */

export function Login({ loginUrl }: { loginUrl: string }) {
  return (
    <div
      style={{
        height: "100vh",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: 22,
        background: "var(--bg)",
      }}
    >
      <h1 style={{ margin: 0, display: "flex", alignItems: "center", gap: 14 }}>
        <img src="/brand/hangar-mark.svg" alt="" width={44} height={44} style={{ display: "block" }} />
        <img className="hg-wordmark-ink" src="/brand/wordmark-ink.png" alt="" style={{ height: 30, width: "auto" }} />
        <img className="hg-wordmark-ivory" src="/brand/wordmark-ivory.png" alt="" style={{ height: 30, width: "auto" }} />
        <span className="sr-only">Hangar</span>
      </h1>
      <div style={{ fontSize: 13, color: "var(--muted)" }}>Sign in to continue</div>
      <a
        href={loginUrl}
        style={{
          fontSize: 14,
          fontWeight: 600,
          padding: "10px 22px",
          borderRadius: 8,
          border: "1px solid var(--fg)",
          background: "var(--fg)",
          color: "var(--bg)",
          textDecoration: "none",
        }}
      >
        Sign in with SSO
      </a>
    </div>
  );
}
