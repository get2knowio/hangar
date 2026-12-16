/* Agent access panel (spec 008): the channel's opt-in state, one-time token display, scope
   choice, and revoke-with-confirmation. Hooks are mocked; shapes follow the generated types. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AgentTokenList, ConnectionCard } from "../../src/lib/api";

const issueMutate = vi.hoisted(() => vi.fn());
const revokeMutate = vi.hoisted(() => vi.fn());
const tokens = vi.hoisted(() => ({ current: undefined as unknown }));

vi.mock("../../src/lib/api", () => ({
  useAgentTokens: () => ({ data: tokens.current, isError: false }),
  useIssueAgentToken: () => ({ mutate: issueMutate, isPending: false, isError: false }),
  useRevokeAgentToken: () => ({ mutate: revokeMutate, isPending: false, isError: false }),
}));

import { AgentAccess } from "../../src/components/AgentAccess";

const connections = [
  { id: "gh-main", label: "gh:get2knowio" },
  { id: "gitea", label: "gitea:homelab" },
] as ConnectionCard[];

function list(over: Partial<AgentTokenList> = {}): AgentTokenList {
  return {
    agent_access_enabled: true,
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
      },
    ],
    ...over,
  };
}

beforeEach(() => {
  issueMutate.mockReset();
  revokeMutate.mockReset();
});

describe("AgentAccess", () => {
  it("explains how to enable the channel when it is off and offers no issue form", () => {
    tokens.current = list({ agent_access_enabled: false, tokens: [] });
    render(<AgentAccess connections={connections} />);
    expect(screen.getByText(/HANGAR_AGENT_ACCESS=true/)).toBeTruthy();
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
