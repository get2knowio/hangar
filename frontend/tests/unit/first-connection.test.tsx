/* Spec 013 — first fleet connection on the Providers screen: every App-flow return is named,
   untested paths are labeled, unavailable capabilities are shown without asking for more
   access, a rejected credential offers its recovery, and "none" is a real selection. */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { connectNotice, pathForForm } from "../../src/lib/connections";

const show = vi.hoisted(() => vi.fn());
const syncMutate = vi.hoisted(() => vi.fn());
const setReposMutate = vi.hoisted(() => vi.fn());
const providersData = vi.hoisted(() => ({ current: undefined as unknown }));
const reposResult = vi.hoisted(() => ({
  data: {
    watching_all: false,
    selected: [] as string[],
    available: [{ name: "api", private: false }],
  },
  isLoading: false,
  isError: false,
}));

vi.mock("../../src/lib/api", () => ({
  useProviders: () => ({ data: providersData.current, isLoading: false, isError: false, refetch: vi.fn() }),
  useAudit: () => ({ data: [] }),
  useAccess: () => ({ data: undefined, isError: false }),
  useSyncConnection: () => ({ mutate: syncMutate, isPending: false, variables: undefined }),
  useAddConnection: () => ({ mutate: vi.fn(), isPending: false }),
  useConnectionRepos: () => reposResult,
  useSetConnectionRepos: () => ({ mutate: setReposMutate, isPending: false }),
  useRemoveConnection: () => ({ mutate: vi.fn(), isPending: false }),
  useReplaceCredential: () => ({ mutate: vi.fn(), isPending: false }),
  useAgentTokens: () => ({ data: undefined, isError: false }),
  useIssueAgentToken: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  useRevokeAgentToken: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
}));
vi.mock("../../src/app/state", () => ({ useToast: () => ({ show }) }));

import { RepoPickerModal } from "../../src/components/ConnectionModals";
import { Providers } from "../../src/screens/Providers";

const PATHS = [
  { id: "github-app", label: "GitHub.com — one-click GitHub App", provider_type: "github", hermetic_tests: ["t"], live_verified: false, note: "no real run" },
  { id: "github-pat", label: "GitHub — personal access token", provider_type: "github", hermetic_tests: ["t"], live_verified: false, note: "no real run" },
];

function card(over: Record<string, unknown> = {}) {
  return {
    id: "gh-acme", label: "gh:acme", type: "GitHub", provider_type: "github", has_credential: true,
    demo: false, credential_status: "ok", scope: "org · acme", auth_mode: "GitHub App", repos: 2,
    writes: false, write_label: "Read-only", remediation: "Deep-link only", base_url: "https://github.com",
    synced: "1m ago", last_sync_at: null, repo_allowlist: null, selection: "all",
    capabilities: ["read_files"], connection_path: "github-app", path_verified_live: false,
    unavailable_capabilities: [
      { capability: "open_pull_request", needs: "GitHub App permission contents: write, pull_requests: write" },
      { capability: "write_settings", needs: "GitHub App permission administration: write" },
    ],
    last_attempt: null, last_attempt_at: null, last_success_at: null,
    coverage: { repos: 2, fresh: 2, stale: 0, never: 0, failing: 0 }, degraded: false,
    ...over,
  };
}

function renderProviders(path = "/providers", cards = [card()]) {
  providersData.current = { access: { mode: "disabled" }, connections: cards, app_registrations: [], connection_paths: PATHS };
  render(
    <MemoryRouter initialEntries={[path]}>
      <Providers />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  show.mockReset();
  syncMutate.mockReset();
  setReposMutate.mockReset();
});

describe("connectNotice — every App-flow return is named", () => {
  it.each([
    ["connect_status=approval_pending", /waiting for an organization owner/i],
    ["connect_status=selection_updated&connection=x", /changed on GitHub/i],
    ["connected=x&connect_status=reconnected", /Reconnected/],
    ["connected=x", /Connected/],
    ["connect_error=installation_incomplete", /did not complete/],
  ])("%s", (query, text) => {
    expect(connectNotice(new URLSearchParams(query))?.text).toMatch(text);
  });

  it("returns nothing on a normal load", () => {
    expect(connectNotice(new URLSearchParams(""))).toBeNull();
  });
});

describe("pathForForm", () => {
  it("names the path each choice leads to", () => {
    expect(pathForForm("github", "https://github.com", "one-click")).toBe("github-app");
    expect(pathForForm("github", "https://github.com", "app")).toBe("github-byo-app");
    expect(pathForForm("github", "https://github.com", "pat")).toBe("github-pat");
    expect(pathForForm("github", "https://ghe.example.com", "pat")).toBe("github-ghes");
    expect(pathForForm("github", "https://acme.ghe.com", "one-click")).toBe("github-ghec-dr");
    expect(pathForForm("gitea", "https://gitea.example.com", "pat")).toBe("gitea-1.24");
  });
});

describe("Providers card (spec 013)", () => {
  it("labels a path with no recorded live run", () => {
    renderProviders();
    expect(screen.getByTestId("path-unverified")).toHaveTextContent(/not verified against a live account/i);
  });

  it("shows unavailable capabilities without offering wider access", () => {
    renderProviders();
    const line = screen.getByTestId("unavailable-capabilities");
    expect(line).toHaveTextContent(/Open fix PRs \(needs GitHub App permission contents: write/);
    expect(line).toHaveTextContent(/Settings fixes/);
    expect(screen.queryByRole("button", { name: /grant|request|upgrade/i })).toBeNull();
  });

  it("reads the selection from the structured field, including none", () => {
    renderProviders("/providers", [card({ selection: "none", repo_allowlist: [], repos: 0 })]);
    expect(screen.getByText("0 · none")).toBeInTheDocument();
  });

  it("offers Reconnect for a rejected one-click App credential", () => {
    renderProviders("/providers", [
      card({ credential_status: "rejected", credential_rejected_at: "2026-12-16T10:00:00+00:00",
             last_attempt: { trigger: "scheduled", outcome: "failed", reason: "credential_rejected" } }),
    ]);
    expect(screen.getByText("Credential rejected")).toBeInTheDocument();
    expect(screen.getByTestId("credential-rejected").getAttribute("title")).toMatch(
      /^The provider rejected this credential .*; first seen /,
    );
    expect(screen.getByRole("link", { name: "Reconnect" })).toHaveAttribute(
      "href",
      "/api/v1/providers/github/app/new?base_url=https%3A%2F%2Fgithub.com&writable=false",
    );
  });

  it("offers Replace credential for a rejected token", () => {
    renderProviders("/providers", [
      card({ connection_path: "github-pat", auth_mode: "PAT", credential_status: "rejected",
             last_attempt: { trigger: "scheduled", outcome: "failed", reason: "credential_rejected" } }),
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Replace credential" }));
    expect(screen.getByLabelText("New credential")).toBeInTheDocument();
  });

  it("follows the connection's credential state, not the last attempt (#210)", () => {
    // Replaced after a refusal: the last attempt still names the old credential's rejection,
    // but the connection's state is ok again, so nothing claims the new one was rejected.
    renderProviders("/providers", [
      card({ connection_path: "github-pat", auth_mode: "PAT", credential_status: "ok",
             last_attempt: { trigger: "scheduled", outcome: "failed", reason: "credential_rejected" } }),
    ]);
    expect(screen.queryByText("Credential rejected")).toBeNull();
    expect(screen.queryByRole("button", { name: "Replace credential" })).toBeNull();
  });

  it("names an approval-pending return and does not sync anything", async () => {
    renderProviders("/providers?connect_status=approval_pending");
    await waitFor(() => expect(show).toHaveBeenCalledWith(expect.stringMatching(/waiting for an organization owner/i), undefined));
    expect(syncMutate).not.toHaveBeenCalled();
  });

  it("syncs the reconnected connection", async () => {
    renderProviders("/providers?connected=gh-acme&connect_status=reconnected");
    await waitFor(() => expect(syncMutate).toHaveBeenCalledWith("gh-acme", expect.anything()));
  });
});

describe("RepoPickerModal — none is a real selection", () => {
  it("saves an empty selection as [] and says nothing will be polled", () => {
    render(<RepoPickerModal connectionId="c" connectionLabel="gh:acme" onClose={vi.fn()} />);
    expect(screen.getByText(/Watching none — nothing will be polled/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /save selection/i }));
    expect(setReposMutate).toHaveBeenCalledWith([], expect.anything());
  });
});
