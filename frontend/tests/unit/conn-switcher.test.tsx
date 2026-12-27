/* The topbar connection switcher's dots (owner report, 0.5.1): a dot is the connection's
   health — never write access, never a hardcoded green. "All connections" has no dot with no
   connections and the worst constituent's colour otherwise; read-only is said in words, with
   what it means and a link to the guide; repo counts are pluralized. */

import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ConnectionCard } from "../../src/lib/api";
import { connectionHealth, fleetHealth } from "../../src/lib/connections";

const state = vi.hoisted(() => ({
  connections: [] as unknown[],
  active: "all",
  setActive: vi.fn(),
}));

vi.mock("../../src/lib/api", () => ({
  useProviders: () => ({ data: { connections: state.connections } }),
  docsUrl: (p: string) => `https://docs.example/${p}`,
}));
vi.mock("../../src/app/state", () => ({
  useConnection: () => ({ active: state.active, setActive: state.setActive }),
}));

import { ConnSwitcher } from "../../src/components/ConnSwitcher";

const OK = { outcome: "ok", reason: null, at: "2026-12-26T10:00:00Z" };

function card(over: Partial<ConnectionCard> = {}): ConnectionCard {
  return {
    id: "gh-pofallon",
    label: "gh:pofallon",
    demo: false,
    credential_status: "ok",
    writes: false,
    repos: 1,
    last_attempt: OK as unknown as ConnectionCard["last_attempt"],
    degraded: false,
    ...over,
  };
}

function openMenu() {
  render(<ConnSwitcher />);
  fireEvent.click(screen.getByTestId("conn-switcher"));
  return screen.getByTestId("conn-switcher-menu");
}

beforeEach(() => {
  state.connections = [];
  state.active = "all";
});

describe("ConnSwitcher", () => {
  it("claims nothing with no connections: no dot, no green, and says there are none", () => {
    const menu = openMenu();
    expect(screen.queryByTestId("conn-switcher-dot")).toBeNull();
    expect(menu.querySelector('[data-tone="pass"]')).toBeNull();
    expect(within(menu).getByTestId("conn-option-all")).toHaveTextContent("no connections");
    expect(within(menu).getByTestId("conn-switcher-legend")).toHaveTextContent("No connections yet");
  });

  it("one healthy read-only connection: green for health, read-only in words, singular repo", () => {
    state.connections = [card()];
    const menu = openMenu();
    const option = within(menu).getByTestId("conn-option-gh-pofallon");
    // The owner's case: the dot used to be yellow for "read-only", explained nowhere.
    expect(option.querySelector("[data-tone]")).toHaveAttribute("data-tone", "pass");
    expect(within(option).getByTestId("conn-status-gh-pofallon")).toHaveTextContent("synced · read-only");
    expect(option).toHaveTextContent("1 repo");
    expect(option).not.toHaveTextContent("1 repos");
    expect(within(menu).getByTestId("conn-option-all")).toHaveTextContent("1 repo");
    const explainer = within(menu).getByTestId("read-only-explainer");
    expect(explainer).toHaveTextContent("cannot open fix PRs or change settings");
    expect(within(explainer).getByRole("link", { name: "How to grant it" })).toHaveAttribute(
      "href",
      "https://docs.example/docs/connecting.md#writable-connections",
    );
    // The legend says what every colour means.
    const legend = within(menu).getByTestId("conn-switcher-legend");
    expect(legend).toHaveTextContent("synced and fresh");
    expect(legend).toHaveTextContent("stale or partly synced");
    expect(legend).toHaveTextContent("sync failing or credential refused");
    expect(legend).toHaveTextContent("not synced yet, or demo data");
  });

  it("the button's dot follows the selection, not a constant", () => {
    state.connections = [card({ last_attempt: { ...OK, outcome: "failed", reason: "provider_error" } as never })];
    state.active = "gh-pofallon";
    render(<ConnSwitcher />);
    expect(screen.getByTestId("conn-switcher-dot")).toHaveAttribute("data-tone", "fail");
    expect(screen.getByTestId("conn-switcher")).toHaveAttribute(
      "title",
      expect.stringContaining("The last sync failed (provider error)"),
    );
  });

  it("All connections takes the worst constituent's colour and names who is not ok", () => {
    state.connections = [
      card({ id: "a", label: "gh:a", repos: 3 }),
      card({ id: "b", label: "gh:b", repos: 2, degraded: true }),
    ];
    render(<ConnSwitcher />);
    expect(screen.getByTestId("conn-switcher-dot")).toHaveAttribute("data-tone", "warn");
    fireEvent.click(screen.getByTestId("conn-switcher"));
    const all = screen.getByTestId("conn-option-all");
    expect(all).toHaveTextContent("1 of 2 need attention");
    expect(all).toHaveTextContent("5 repos");
    expect(all).toHaveAttribute("title", "gh:b: stale");
  });

  it("a writable connection is not called read-only", () => {
    state.connections = [card({ writes: true })];
    const menu = openMenu();
    expect(within(menu).queryByTestId("read-only-gh-pofallon")).toBeNull();
    expect(within(menu).queryByTestId("read-only-explainer")).toBeNull();
  });
});

describe("connectionHealth / fleetHealth", () => {
  it.each([
    [{ demo: true }, "unknown", "demo"],
    [{ credential_status: "rejected" }, "fail", "credential rejected"],
    [{ credential_status: "missing" }, "fail", "no credential"],
    [{ credential_status: "unreadable" }, "fail", "credential unreadable"],
    [{ last_attempt: null }, "unknown", "not synced yet"],
    [{ last_attempt: { ...OK, outcome: "failed" } }, "fail", "last sync failed"],
    [{ last_attempt: { ...OK, outcome: "partial", reason: "rate_limited" } }, "warn", "last sync partial"],
    [{ degraded: true }, "warn", "stale"],
    [{}, "pass", "synced"],
    [{ writes: true }, "pass", "synced"],
  ])("%j → %s (%s)", (over, tone, label) => {
    const h = connectionHealth(card(over as Partial<ConnectionCard>));
    expect([h.tone, h.label]).toEqual([tone, label]);
  });

  it("write access never changes the colour", () => {
    expect(connectionHealth(card({ writes: false })).tone).toBe(connectionHealth(card({ writes: true })).tone);
  });

  it("is null for no connections and green only when every connection is synced", () => {
    expect(fleetHealth([])).toBeNull();
    expect(fleetHealth([card(), card({ id: "b" })])?.tone).toBe("pass");
    expect(fleetHealth([card(), card({ id: "b", demo: true })])?.tone).toBe("unknown");
    expect(fleetHealth([card({ degraded: true }), card({ id: "b", credential_status: "rejected" })])?.tone).toBe(
      "fail",
    );
  });
});

describe("dismissing the menu (owner report, 0.5.2)", () => {
  beforeEach(() => {
    state.connections = [card()];
    state.active = "all";
  });

  function openMenu() {
    render(
      <div>
        <p data-testid="elsewhere">page</p>
        <ConnSwitcher />
      </div>,
    );
    fireEvent.click(screen.getByTestId("conn-switcher"));
    expect(screen.getByTestId("conn-switcher-menu")).toBeInTheDocument();
  }

  it("closes on a press anywhere outside it", () => {
    openMenu();
    fireEvent.pointerDown(screen.getByTestId("elsewhere"));
    expect(screen.queryByTestId("conn-switcher-menu")).toBeNull();
  });

  it("closes on Escape", () => {
    openMenu();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("conn-switcher-menu")).toBeNull();
  });

  it("stays open for a press inside the menu, and the trigger still toggles it", () => {
    openMenu();
    fireEvent.pointerDown(screen.getByTestId("conn-switcher-legend"));
    expect(screen.getByTestId("conn-switcher-menu")).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByTestId("conn-switcher"));
    fireEvent.click(screen.getByTestId("conn-switcher"));
    expect(screen.queryByTestId("conn-switcher-menu")).toBeNull();
  });
});
