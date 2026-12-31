/* Agent access panel (spec 008): the channel's opt-in state, one-time token display, scope
   choice, and revoke-with-confirmation. Hooks are mocked; shapes follow the generated types. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type {
  AgentAccessSetting,
  AgentTokenList,
  ConnectionCard,
  ServiceTokenScope,
} from "../../src/lib/api";

const issueMutate = vi.hoisted(() => vi.fn());
const revokeMutate = vi.hoisted(() => vi.fn());
const switchMutate = vi.hoisted(() => vi.fn());
const tokens = vi.hoisted(() => ({ current: undefined as unknown }));
const setting = vi.hoisted(() => ({ current: undefined as unknown }));
const switchError = vi.hoisted(() => ({ current: null as Error | null }));
const scopeMutate = vi.hoisted(() => vi.fn());

vi.mock("../../src/lib/api", () => ({
  useAgentTokens: () => ({ data: tokens.current, isError: false }),
  useAgentAccess: () => ({ data: setting.current, isError: false }),
  useIssueAgentToken: () => ({ mutate: issueMutate, isPending: false, isError: false }),
  useRevokeAgentToken: () => ({ mutate: revokeMutate, isPending: false, isError: false }),
  useSetServiceTokenScope: () => ({ mutate: scopeMutate, isPending: false, isError: false }),
  useSwitchAgentAccess: () => ({
    mutate: switchMutate,
    isPending: false,
    isError: switchError.current !== null,
    error: switchError.current,
  }),
}));

import { AgentAccess } from "../../src/components/AgentAccess";

const connections = [
  { id: "gh-main", label: "gh:get2knowio" },
  { id: "gitea", label: "gitea:homelab" },
] as ConnectionCard[];

function list(over: Partial<AgentTokenList> = {}): AgentTokenList {
  return {
    agent_access_enabled: true,
    agent_auth: "tokens",
    agent_fix_pr_enabled: false,
    max_expiry_days: 90,
    fix_pr_max_expiry_days: 30,
    scopes_available: ["findings:read", "verify"],
    tokens: [
      {
        id: "at_0123456789ab",
        name: "laptop agent",
        scopes: ["findings:read"],
        connection_ids: ["gh-main"],
        repos: null,
        issued_by: "operator",
        issued_access_mode: "disabled",
        created_at: "2026-12-01T00:00:00Z",
        expires_at: "2099-01-01T00:00:00Z",
        revoked_at: null,
        last_used_at: null,
        active: true,
        suspended: false,
        suspended_reason: null,
      },
    ],
    ...over,
  };
}

function access(over: Partial<AgentAccessSetting> = {}): AgentAccessSetting {
  return {
    enabled: true,
    source: "environment",
    environment_default: true,
    locked: false,
    updated_at: null,
    updated_by: null,
    mcp_path: "/mcp",
    service_token_configured: false,
    service_token_verify: false,
    agent_auth: "tokens",
    service_token_scope: null,
    platform_peers_configured: false,
    ...over,
  };
}

function scopeOf(over: Partial<ServiceTokenScope> = {}): ServiceTokenScope {
  return {
    source: "environment",
    all_connections: true,
    connection_ids: [],
    verify: false,
    environment_verify: false,
    verify_locked: false,
    updated_at: null,
    updated_by: null,
    ...over,
  };
}

beforeEach(() => {
  issueMutate.mockReset();
  revokeMutate.mockReset();
  switchMutate.mockReset();
  scopeMutate.mockReset();
  switchError.current = null;
  setting.current = access();
});

describe("AgentAccess", () => {
  it("explains how to enable the channel when it is off and offers no issue form", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({ enabled: false, environment_default: false });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("issue-disabled").textContent).toMatch(/no token can be issued/);
    expect(screen.getByTestId("issue-disabled").textContent).toMatch(/Turn it on above/);
    expect(screen.getByTestId("agent-access-source").textContent).toBe(
      "Follows HANGAR_AGENT_ACCESS=false (not switched in Hangar yet) — switching, or pinning, stores your choice and the variable no longer changes it.",
    );
    expect(screen.queryByRole("button", { name: "Issue token" })).toBeNull();
  });

  it("issues a read-only token by default and shows the value once", () => {
    tokens.current = list();
    render(<AgentAccess connections={connections} />);
    const issueBtn = screen.getByRole("button", { name: "Issue token" }) as HTMLButtonElement;
    expect(issueBtn.disabled).toBe(true); // name and a connection are required
    fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "ci agent" } });
    fireEvent.click(screen.getByLabelText("gh:get2knowio"));
    fireEvent.click(issueBtn);
    expect(issueMutate).toHaveBeenCalledTimes(1);
    const [body, opts] = issueMutate.mock.calls[0];
    expect(body).toEqual({
      name: "ci agent",
      connection_ids: ["gh-main"],
      repos: null,
      scopes: ["findings:read"],
      expires_in_days: 30,
    });
    act(() => opts.onSuccess({ token: "hgr_at_0123456789ab_secret", info: list().tokens[0] }));
    expect(screen.getByTestId("issued-token").textContent).toBe("hgr_at_0123456789ab_secret");
    expect(screen.getByText(/will not show it again/)).toBeTruthy();
    // Spec 016: the operator is told where agents connect, and the token never rides in a URL.
    const endpoint = screen.getByTestId("mcp-endpoint").textContent ?? "";
    expect(endpoint).toContain(`${window.location.origin}/mcp`);
    expect(endpoint).toContain("Authorization: Bearer");
    expect(endpoint).not.toContain("hgr_at_");
    fireEvent.click(screen.getByRole("button", { name: "I’ve stored it" }));
    expect(screen.queryByTestId("issued-token")).toBeNull();
  });

  it("adds the verify scope only when asked", () => {
    tokens.current = list();
    render(<AgentAccess connections={connections} />);
    fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "a" } });
    fireEvent.click(screen.getByLabelText("gitea:homelab"));
    fireEvent.click(screen.getByLabelText(/Allow verify/));
    fireEvent.click(screen.getByRole("button", { name: "Issue token" }));
    expect(issueMutate.mock.calls[0][0].scopes).toEqual(["findings:read", "verify"]);
  });

  it("offers fix PRs only when the server allows them (spec 012)", () => {
    tokens.current = list();
    render(<AgentAccess connections={connections} />);
    expect(screen.queryByLabelText(/Allow fix PRs/)).toBeNull();
    expect(screen.getByText(/It grants no write access/)).toBeTruthy();
  });

  it("issues a fix:pr token only for one connection and named repositories, short-lived", () => {
    tokens.current = list({ agent_fix_pr_enabled: true });
    render(<AgentAccess connections={connections} />);
    fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "fixer" } });
    fireEvent.click(screen.getByLabelText("gh:get2knowio"));
    fireEvent.change(screen.getByLabelText("Expiry"), { target: { value: "90" } });
    fireEvent.click(screen.getByLabelText(/Allow fix PRs/));
    const issueBtn = screen.getByRole("button", { name: "Issue token" }) as HTMLButtonElement;
    expect(issueBtn.disabled).toBe(true); // no repositories yet
    expect(screen.getByText(/exactly one connection and the repositories/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Repositories"), { target: { value: "api, web api" } });
    fireEvent.click(screen.getByLabelText("gitea:homelab"));
    expect(issueBtn.disabled).toBe(true); // two connections
    fireEvent.click(screen.getByLabelText("gitea:homelab"));
    expect(issueBtn.disabled).toBe(false);
    const expiry = screen.getByLabelText("Expiry") as HTMLSelectElement;
    expect([...expiry.options].map((o) => Number(o.value))).toEqual([1, 7, 30]);
    fireEvent.click(issueBtn);
    expect(issueMutate.mock.calls[0][0]).toEqual({
      name: "fixer",
      connection_ids: ["gh-main"],
      repos: [
        { connection_id: "gh-main", repo_id: "api" },
        { connection_id: "gh-main", repo_id: "web" },
      ],
      scopes: ["findings:read", "fix:pr"],
      expires_in_days: 30,
    });
  });

  it("revokes only after confirmation and never lists a token value", () => {
    tokens.current = list();
    const { container } = render(<AgentAccess connections={connections} />);
    expect(container.textContent).not.toContain("hgr_");
    fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
    expect(revokeMutate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm revoke" }));
    expect(revokeMutate).toHaveBeenCalledWith("at_0123456789ab", expect.anything());
  });

  it("shows revoked and expired tokens honestly", () => {
    const base = list().tokens[0];
    tokens.current = list({
      tokens: [
        { ...base, id: "at_aaaaaaaaaaaa", revoked_at: "2026-12-02T00:00:00Z", active: false },
        { ...base, id: "at_bbbbbbbbbbbb", expires_at: "2020-01-01T00:00:00Z", active: false },
      ],
    });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByText("revoked")).toBeTruthy();
    expect(screen.getByText("expired")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Revoke" })).toHaveLength(1);
  });
});

describe("AgentAccess switch", () => {
  it("turns agent access on only after a confirmation that says what it allows", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({ enabled: false, environment_default: false });
    render(<AgentAccess connections={connections} />);
    const sw = screen.getByRole("switch", { name: "Agent access (MCP)" }) as HTMLInputElement;
    expect(sw.checked).toBe(false);
    expect(screen.getByTestId("agent-access-endpoint").textContent).toContain(
      `${window.location.origin}/mcp`,
    );
    fireEvent.click(sw);
    expect(switchMutate).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Turn on agent access" });
    const text = dialog.textContent ?? "";
    expect(text).toContain(`${window.location.origin}/mcp`);
    expect(text).toMatch(/findings, fix plans and verification results/);
    expect(text).toMatch(/cannot open pull requests/);
    expect(text).toMatch(/scoped, expire and can be revoked/);
    fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(switchMutate).toHaveBeenCalledWith(true, expect.anything());
  });

  it("shows the asked-for state as pending while the confirmation is open, and backs out on a second click", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({ enabled: false, environment_default: false });
    render(<AgentAccess connections={connections} />);
    const sw = screen.getByRole("switch", { name: "Agent access (MCP)" }) as HTMLInputElement;
    expect(screen.queryByTestId("agent-access-pending")).toBeNull();
    fireEvent.click(sw);
    // The box follows the click, so it does not look disabled; nothing is stored yet.
    expect(sw.checked).toBe(true);
    expect(screen.getByTestId("agent-access-pending").textContent).toMatch(
      /confirm below to turn agent access on/,
    );
    expect(sw.getAttribute("aria-describedby")).toBe("agent-access-pending");
    expect(switchMutate).not.toHaveBeenCalled();
    fireEvent.click(sw);
    expect(sw.checked).toBe(false);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByTestId("agent-access-pending")).toBeNull();
    expect(switchMutate).not.toHaveBeenCalled();
  });

  it("returns the box to the stored state on Cancel", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({ enabled: false, environment_default: false });
    render(<AgentAccess connections={connections} />);
    const sw = screen.getByRole("switch", { name: "Agent access (MCP)" }) as HTMLInputElement;
    fireEvent.click(sw);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(sw.checked).toBe(false);
    expect(switchMutate).not.toHaveBeenCalled();
  });

  it("says fix pull requests are possible when the instance allows them", () => {
    tokens.current = list({ agent_access_enabled: false, agent_fix_pr_enabled: true, tokens: [] });
    setting.current = access({ enabled: false, environment_default: false });
    render(<AgentAccess connections={connections} />);
    fireEvent.click(screen.getByRole("switch", { name: "Agent access (MCP)" }));
    const text = screen.getByRole("dialog").textContent ?? "";
    expect(text).toMatch(/fix:pr scope may open the exact fix PR/);
    expect(text).not.toMatch(/cannot open pull requests/);
  });

  it("can be cancelled without switching anything", () => {
    tokens.current = list();
    render(<AgentAccess connections={connections} />);
    fireEvent.click(screen.getByRole("switch", { name: "Agent access (MCP)" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(switchMutate).not.toHaveBeenCalled();
  });

  it("turning off warns that tokens are suspended, not deleted, and lists them as suspended", () => {
    tokens.current = list();
    setting.current = access({
      source: "hangar",
      updated_at: "2026-12-20T10:00:00Z",
      updated_by: "paul",
    });
    const { rerender } = render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("agent-access-source").textContent).toBe(
      "Turned on in Hangar on 2026-12-20 by paul.",
    );
    fireEvent.click(screen.getByRole("switch", { name: "Agent access (MCP)" }));
    expect(screen.getByRole("dialog", { name: "Turn off agent access" }).textContent).toMatch(
      /suspended, not deleted/,
    );
    fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
    expect(switchMutate).toHaveBeenCalledWith(false, expect.anything());

    // The server's answer: off, the token suspended (not active), issuance closed.
    const base = list().tokens[0];
    tokens.current = list({
      agent_access_enabled: false,
      tokens: [{ ...base, active: false, suspended: true }],
    });
    setting.current = access({
      enabled: false,
      source: "hangar",
      updated_at: "2026-12-21T10:00:00Z",
      updated_by: "paul",
    });
    rerender(<AgentAccess connections={connections} />);
    expect(screen.getByText("suspended")).toBeTruthy();
    expect(screen.getByTestId("issue-disabled").textContent).toMatch(/tokens below are suspended/);
    expect(screen.queryByRole("button", { name: "Issue token" })).toBeNull();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeTruthy(); // still revocable
  });

  it("shows a lock by the host operator and offers no switch", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({ enabled: false, environment_default: false, locked: true });
    render(<AgentAccess connections={connections} />);
    const sw = screen.getByRole("switch", { name: "Agent access (MCP)" }) as HTMLInputElement;
    expect(sw.disabled).toBe(true);
    expect(screen.getByTestId("agent-access-source").textContent).toMatch(
      /Locked by the host operator \(HANGAR_AGENT_ACCESS_LOCKED\)/,
    );
    fireEvent.click(sw);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("pins the state the variable gives, so a later change of the variable does not decide it", () => {
    tokens.current = list();
    render(<AgentAccess connections={connections} />);
    fireEvent.click(screen.getByRole("button", { name: "Pin on" }));
    expect(switchMutate).toHaveBeenCalledWith(true);
    expect(screen.queryByRole("dialog")).toBeNull(); // opens or closes nothing now
  });

  it("offers no pin once a choice is stored, or while locked", () => {
    tokens.current = list();
    setting.current = access({ source: "hangar", updated_at: "2026-12-20T10:00:00Z", updated_by: "paul" });
    const { rerender } = render(<AgentAccess connections={connections} />);
    expect(screen.queryByRole("button", { name: /^Pin/ })).toBeNull();
    setting.current = access({ locked: true });
    rerender(<AgentAccess connections={connections} />);
    expect(screen.queryByRole("button", { name: /^Pin/ })).toBeNull();
  });

  it("says an unreadable stored choice keeps agent access off and offers to repair it", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({
      enabled: false,
      source: "invalid",
      environment_default: true,
      updated_at: "2026-12-20T10:00:00Z",
      updated_by: "hand",
    });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("agent-access-source").textContent).toMatch(
      /stored in Hangar is unreadable, so agent access is refused \(HANGAR_AGENT_ACCESS is not consulted\)/,
    );
    expect((screen.getByRole("switch", { name: "Agent access (MCP)" }) as HTMLInputElement).checked).toBe(
      false,
    );
    fireEvent.click(screen.getByRole("button", { name: "Pin off" }));
    expect(switchMutate).toHaveBeenCalledWith(false);
  });

  it("shows the service token's status, never a value", () => {
    tokens.current = list();
    const { unmount } = render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("agent-service-token").textContent).toBe("Service token: not configured.");
    unmount();

    setting.current = access({ service_token_configured: true });
    const on = render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("agent-service-token").textContent).toBe(
      "Service token: configured (from HANGAR_AGENT_SERVICE_TOKEN) — read-only, cannot open pull requests; cannot request verifications; suspended while agent access is off.",
    );
    on.unmount();

    // Verify allowed: the line says so.
    setting.current = access({ service_token_configured: true, service_token_verify: true });
    const verify = render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("agent-service-token").textContent).toBe(
      "Service token: configured (from HANGAR_AGENT_SERVICE_TOKEN) — read-only, cannot open pull requests; may request verifications (fresh provider reads); suspended while agent access is off.",
    );
    verify.unmount();

    // Channel off: the same line says the token is refused right now.
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    setting.current = access({ enabled: false, service_token_configured: true });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("agent-service-token").textContent).toBe(
      "Service token: configured (from HANGAR_AGENT_SERVICE_TOKEN) — read-only, cannot open pull requests; cannot request verifications; suspended while agent access is off (suspended now).",
    );
  });

  it("offers the service token's scope under its line in tokens mode, and saves a narrowing", () => {
    tokens.current = list();
    setting.current = access({
      service_token_configured: true,
      service_token_scope: scopeOf(),
    });
    render(<AgentAccess connections={connections} />);
    // Today's screen stays: the issue form is still there.
    expect(screen.getByRole("button", { name: "Issue token" })).toBeTruthy();
    expect(screen.getByTestId("service-token-scope-source").textContent).toBe(
      "Not scoped in Hangar yet: every connection; verify follows HANGAR_AGENT_SERVICE_TOKEN_VERIFY=false.",
    );
    const all = screen.getByLabelText(/All connections/) as HTMLInputElement;
    expect(all.checked).toBe(true);
    expect(screen.queryByLabelText("Service token may read gh:get2knowio")).toBeNull();
    fireEvent.click(all);
    fireEvent.click(screen.getByLabelText("Service token may read gitea:homelab"));
    fireEvent.click(screen.getByLabelText("Service token may verify"));
    fireEvent.click(screen.getByRole("button", { name: "Save scope" }));
    expect(scopeMutate).toHaveBeenCalledWith({
      all_connections: false,
      connection_ids: ["gitea"],
      verify: true,
    });
  });

  it("shows a stored scope, saves nothing unchanged, and names removed connections", () => {
    tokens.current = list();
    setting.current = access({
      service_token_configured: true,
      service_token_scope: scopeOf({
        source: "hangar",
        all_connections: false,
        connection_ids: ["gh-main", "gone"],
        verify: false,
        updated_at: "2026-12-30T10:00:00Z",
        updated_by: "paul",
      }),
    });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("service-token-scope-source").textContent).toBe(
      "Scoped in Hangar on 2026-12-30 by paul.",
    );
    expect((screen.getByLabelText("Service token may read gh:get2knowio") as HTMLInputElement).checked).toBe(
      true,
    );
    expect((screen.getByLabelText("Service token may read gitea:homelab") as HTMLInputElement).checked).toBe(
      false,
    );
    expect((screen.getByRole("button", { name: "Save scope" }) as HTMLButtonElement).disabled).toBe(true);
    const goneNote = screen.getByTestId("service-token-scope-gone").textContent ?? "";
    expect(goneNote).toMatch(/gone/);
    expect(goneNote).toMatch(/not current connections/);
    expect(goneNote).toMatch(/saving drops them/);
  });

  it("says an unreadable stored scope reaches nothing and lets it be saved again", () => {
    tokens.current = list();
    setting.current = access({
      service_token_configured: true,
      service_token_scope: scopeOf({ source: "invalid", all_connections: false, connection_ids: [] }),
    });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByTestId("service-token-scope-source").textContent).toMatch(/reaches no connection/);
    expect((screen.getByRole("button", { name: "Save scope" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows a locked verify and saves the variable's value with a narrowing", () => {
    tokens.current = list();
    setting.current = access({
      service_token_configured: true,
      service_token_scope: scopeOf({ verify_locked: true, environment_verify: true, verify: true }),
    });
    render(<AgentAccess connections={connections} />);
    const verify = screen.getByLabelText("Service token may verify") as HTMLInputElement;
    expect(verify.disabled).toBe(true);
    expect(verify.checked).toBe(true);
    expect(screen.getByTestId("service-token-verify-locked").textContent).toMatch(
      /HANGAR_AGENT_SERVICE_TOKEN_VERIFY_LOCKED.*HANGAR_AGENT_SERVICE_TOKEN_VERIFY=true decides/,
    );
    fireEvent.click(verify); // disabled: no change
    fireEvent.click(screen.getByLabelText(/All connections/));
    fireEvent.click(screen.getByLabelText("Service token may read gh:get2knowio"));
    fireEvent.click(screen.getByRole("button", { name: "Save scope" }));
    expect(scopeMutate).toHaveBeenCalledWith({
      all_connections: false,
      connection_ids: ["gh-main"],
      verify: true,
    });
  });

  it("offers no scope controls without a service token", () => {
    tokens.current = list();
    render(<AgentAccess connections={connections} />);
    expect(screen.queryByTestId("service-token-scope")).toBeNull();
  });

  describe("platform mode (HANGAR_AGENT_AUTH=platform)", () => {
    const platform = () =>
      access({
        agent_auth: "platform",
        service_token_configured: true,
        service_token_scope: scopeOf(),
        platform_peers_configured: true,
      });

    it("shows only the switch, where it answers from, the platform line and the scope — no issue form", () => {
      tokens.current = list({ agent_auth: "platform", tokens: [] });
      setting.current = platform();
      const { container } = render(<AgentAccess connections={connections} />);
      expect(screen.getByRole("switch", { name: "Agent access (MCP)" })).toBeTruthy();
      expect(screen.getByTestId("agent-access-endpoint").textContent).toBe(
        "Reachable only from the platform's network (HANGAR_AGENT_PLATFORM_PEERS) — agents connect through the platform.",
      );
      // Hangar's own MCP URL is never shown: it answers only the platform's network.
      expect(container.textContent).not.toContain(window.location.origin);
      expect(container.textContent).not.toMatch(/MCP endpoint/);
      expect(screen.getByTestId("agent-auth-platform").textContent).toBe(
        "Agent tokens are managed by the authenticating platform in front of Hangar (HANGAR_AGENT_AUTH=platform).",
      );
      expect(screen.getByTestId("service-token-scope")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Issue token" })).toBeNull();
      expect(screen.queryByLabelText("Token name")).toBeNull();
      expect(screen.queryByTestId("issue-disabled")).toBeNull();
      expect(screen.queryByTestId("platform-earlier-tokens")).toBeNull();
    });

    it("lists earlier tokens as suspended with a confirmed revoke", () => {
      const base = list().tokens[0];
      tokens.current = list({
        agent_auth: "platform",
        tokens: [
          { ...base, active: false, suspended: true, suspended_reason: "platform_managed" },
          { ...base, id: "at_revoked0000", name: "old", active: false, revoked_at: "2026-12-01T00:00:00Z" },
        ],
      });
      setting.current = platform();
      render(<AgentAccess connections={connections} />);
      const earlier = screen.getByTestId("platform-earlier-tokens");
      expect(earlier.textContent).toMatch(
        /laptop agent — issued by operator; suspended \(platform-managed\)/,
      );
      expect(earlier.textContent).not.toMatch(/old/); // revoked ones are not listed
      expect(screen.queryByRole("table")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
      expect(revokeMutate).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Confirm revoke" }));
      expect(revokeMutate.mock.calls[0][0]).toBe("at_0123456789ab");
    });

    it("keeps the pending switch and confirmation, worded for the platform", () => {
      tokens.current = list({ agent_auth: "platform", agent_access_enabled: false, tokens: [] });
      setting.current = access({ ...platform(), enabled: false });
      render(<AgentAccess connections={connections} />);
      const sw = screen.getByRole("switch", { name: "Agent access (MCP)" }) as HTMLInputElement;
      fireEvent.click(sw);
      expect(sw.checked).toBe(true);
      expect(screen.getByTestId("agent-access-pending").textContent).toMatch(/turn agent access on/);
      const dialog = screen.getByRole("dialog", { name: "Turn on agent access" });
      expect(dialog.textContent).toMatch(/authenticating platform in front of Hangar/);
      expect(dialog.textContent).toMatch(/issues no agent tokens/);
      expect(dialog.textContent).toMatch(/from its own network/);
      expect(dialog.textContent).not.toContain(window.location.origin);
      expect(screen.getByTestId("agent-access-endpoint").textContent).toMatch(
        /platform is refused too/,
      );
      fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
      expect(switchMutate.mock.calls[0][0]).toBe(true);
    });

    it("words turning it off without Hangar's URL", () => {
      tokens.current = list({ agent_auth: "platform", tokens: [] });
      setting.current = platform();
      const { container } = render(<AgentAccess connections={connections} />);
      fireEvent.click(screen.getByRole("switch", { name: "Agent access (MCP)" }));
      const dialog = screen.getByRole("dialog", { name: "Turn off agent access" });
      expect(dialog.textContent).toMatch(/refuses every agent request at once, on \/mcp and \/api\/v1\/agent\//);
      expect(container.textContent).not.toContain(window.location.origin);
    });

    it("says the agent paths answer no one when no platform network is configured", () => {
      tokens.current = list({ agent_auth: "platform", tokens: [] });
      setting.current = access({ ...platform(), platform_peers_configured: false });
      const { container } = render(<AgentAccess connections={connections} />);
      expect(screen.getByTestId("agent-access-endpoint").textContent).toMatch(
        /HANGAR_AGENT_PLATFORM_PEERS is not set, so the agent paths answer no one/,
      );
      expect(container.textContent).not.toContain(window.location.origin);
    });
  });

  it("surfaces a refused switch as an error", () => {
    tokens.current = list();
    switchError.current = new Error("The host operator locked agent access");
    render(<AgentAccess connections={connections} />);
    expect(screen.getByRole("alert").textContent).toMatch(/locked agent access/);
  });
});
