/* Spec 003 (FR-005/FR-013): the shell must make an evaluation (no access control) instance and
   every posture warning visible on every screen, from GET /access — and must say so honestly
   when the posture cannot be read, rather than implying the instance is protected. */

import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const accessResult = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock("../../src/lib/api", () => ({ useAccess: () => accessResult.current }));

import { AccessBanner } from "../../src/components/AccessNotice";

function posture(overrides: Record<string, unknown> = {}) {
  return {
    mode: "forward-auth",
    selector: "HANGAR_ACCESS_MODE",
    evaluation: false,
    bind: { host: "0.0.0.0", public: true, public_bind_allowed: true },
    identity: { allowed_users: ["alice"], allowed_groups: [], user_header: "X-Forwarded-User" },
    proxy_trust: { cidrs: ["172.30.5.0/24"], secret_configured: true },
    oidc: null,
    encryption: { status: "fernet", previous_configured: false, can_store: true },
    credentials: { ok: 1, missing: 0, unreadable: 0, demo: 0 },
    ignored: [],
    warnings: [],
    ...overrides,
  };
}

beforeEach(() => {
  accessResult.current = { data: undefined, isError: false };
});

describe("AccessBanner", () => {
  it("renders nothing for a protected instance with no warnings", () => {
    accessResult.current = { data: posture(), isError: false };
    render(<AccessBanner />);
    expect(screen.queryByRole("status", { name: "Access posture" })).toBeNull();
  });

  it("warns visibly in evaluation (disabled) mode on a loopback bind", () => {
    accessResult.current = {
      data: posture({
        mode: "disabled",
        evaluation: true,
        bind: { host: "127.0.0.1", public: false, public_bind_allowed: false },
        warnings: [{ code: "evaluation-mode", message: "Access control is disabled." }],
      }),
      isError: false,
    };
    render(<AccessBanner />);
    const banner = screen.getByRole("status", { name: "Access posture" });
    expect(banner).toHaveTextContent("Evaluation mode — no access control.");
    expect(banner).toHaveTextContent("Reachable only from this machine (127.0.0.1).");
  });

  it("lists non-evaluation warnings for a protected instance", () => {
    accessResult.current = {
      data: posture({
        warnings: [{ code: "unreadable-credentials", message: "1 stored credential cannot be decrypted." }],
      }),
      isError: false,
    };
    render(<AccessBanner />);
    expect(screen.getByLabelText("Access warnings")).toHaveTextContent(
      "1 stored credential cannot be decrypted.",
    );
  });

  it("says the posture is unavailable instead of implying protection on error", () => {
    accessResult.current = { data: undefined, isError: true };
    render(<AccessBanner />);
    expect(screen.getByRole("status", { name: "Access posture" })).toHaveTextContent(
      "Access posture unavailable.",
    );
  });
});
