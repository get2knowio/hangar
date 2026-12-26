/* Connection display helpers (spec 013). Everything here reads structured contract fields
   (selection, unavailable_capabilities, connection_path, connect_status) — never a display
   string — and keeps the wording in one place for the Providers screen and its dialogs. */

import type { ConnectionCard, ConnectionPath } from "./api";

export const CAPABILITY_LABEL: Record<string, string> = {
  open_pull_request: "Open fix PRs",
  write_settings: "Settings fixes",
};

export const SELECTION_LABEL: Record<string, string> = {
  all: "all",
  subset: "selected",
  none: "none",
};

/** The toast for a return from the GitHub App flow, or null when the URL carries none. */
export function connectNotice(params: URLSearchParams): { text: string; tone?: "error" } | null {
  const status = params.get("connect_status");
  const error = params.get("connect_error");
  if (error) {
    const reason: Record<string, string> = {
      installation_incomplete: "the installation did not complete — run Connect with GitHub again",
      installation_lookup_failed: "Hangar could not read the installation from GitHub",
      conversion_failed: "GitHub did not hand back the new App",
      no_registration: "no App is registered for that host — start again",
      cannot_store: "Hangar has no usable HANGAR_SECRET_KEY, so it could not store the App's key — set one and restart; nothing was created on GitHub",
    };
    return { text: `Couldn’t connect to GitHub (${reason[error] ?? error.replace(/_/g, " ")})`, tone: "error" };
  }
  if (status === "approval_pending") {
    return { text: "Installation requested — waiting for an organization owner to approve it on GitHub. Nothing was created." };
  }
  if (status === "selection_updated") {
    return { text: "Repository access changed on GitHub — refreshing that connection" };
  }
  if (status === "reconnected") return { text: "Reconnected · fetching repos…" };
  if (params.get("connected")) return { text: "Connected · fetching repos…" };
  return null;
}

/** The advertised path a card was made through, from the served qualification table. */
export function pathOf(card: ConnectionCard, paths: ConnectionPath[] | undefined): ConnectionPath | undefined {
  return (paths ?? []).find((p) => p.id === card.connection_path);
}

/** The path a NEW connection would take, from the add dialog's choices. */
export function pathForForm(
  providerType: "github" | "gitea",
  host: string,
  method: "one-click" | "pat" | "reuse" | "app",
): string {
  if (providerType === "gitea") return "gitea-1.24";
  let hostname: string;
  try {
    hostname = new URL(host.trim() || "https://github.com").hostname;
  } catch {
    hostname = host.trim();
  }
  if (hostname !== "github.com" && hostname !== "www.github.com") {
    return hostname.endsWith(".ghe.com") ? "github-ghec-dr" : "github-ghes";
  }
  if (method === "one-click") return "github-app";
  if (method === "app") return "github-byo-app";
  return "github-pat";
}

/** The provider refused this connection's stored credential (#210). Read from the connection's
 *  own credential state, not the last sync attempt: replacing the credential clears the state at
 *  once, while the last attempt keeps describing the old credential until the next sync. */
export function credentialRejected(card: ConnectionCard): boolean {
  return card.credential_status === "rejected";
}
