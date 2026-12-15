/* Access posture notices (spec 003, FR-005/FR-013/FR-017). The shell banner makes an
   evaluation (no access control) instance and every operator-relevant warning visible on
   every screen; the warning list is reused by the Add-connection dialog so ignored
   restrictions and a missing encryption key are visible BEFORE a provider is connected.
   Everything rendered comes from GET /api/v1/access — never inferred client-side. */

import type { AccessPosture } from "../lib/api";
import { useAccess } from "../lib/api";

export function modeLabel(mode: AccessPosture["mode"]): string {
  if (mode === "forward-auth") return "forward-auth (reverse proxy)";
  if (mode === "oidc") return "OIDC sign-in";
  return "disabled (evaluation)";
}

/** The posture's warnings as a list, with the ignored settings named. */
export function AccessWarningList({ posture }: { posture: AccessPosture }) {
  const warnings = posture.warnings ?? [];
  if (warnings.length === 0) return null;
  return (
    <ul
      aria-label="Access warnings"
      style={{ margin: 0, padding: "0 0 0 16px", fontSize: 11, color: "var(--fg-2)", lineHeight: 1.5 }}
    >
      {warnings.map((w) => (
        <li key={`${w.code}:${w.message}`} data-code={w.code}>
          {w.message}
        </li>
      ))}
    </ul>
  );
}

/** Shell-wide strip: shown when the instance runs without access control or has warnings. */
export function AccessBanner() {
  const access = useAccess();
  const posture = access.data;
  if (access.isError) {
    return (
      <div role="status" aria-label="Access posture" style={stripStyle}>
        <strong>Access posture unavailable.</strong> Hangar could not report how this instance is
        protected.
      </div>
    );
  }
  if (!posture) return null;
  const warnings = posture.warnings ?? [];
  if (!posture.evaluation && warnings.length === 0) return null;
  const others = warnings.filter((w) => w.code !== "evaluation-mode");
  return (
    <div role="status" aria-label="Access posture" style={stripStyle}>
      {posture.evaluation ? (
        <div>
          <strong>Evaluation mode — no access control.</strong>{" "}
          {posture.bind.public
            ? `Anyone who can reach ${posture.bind.host} can use this instance.`
            : `Reachable only from this machine (${posture.bind.host}).`}
        </div>
      ) : (
        <div>
          <strong>Access: {modeLabel(posture.mode)}</strong> — review before connecting providers.
        </div>
      )}
      {others.length > 0 && (
        <div style={{ marginTop: 4 }}>
          <AccessWarningList posture={{ ...posture, warnings: others }} />
        </div>
      )}
    </div>
  );
}

const stripStyle = {
  flex: "none" as const,
  padding: "8px 18px",
  fontSize: 12,
  color: "var(--fg)",
  background: "var(--warn-bg)",
  borderBottom: "1px solid var(--border)",
};
