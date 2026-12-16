/* First-run guide and demo banner (spec 014). Everything rendered comes from the server's
   FirstRun document; these tests pin that each state is spelled out in text, each action does
   what its kind says, failures are surfaced, and the demo is labelled. */

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FirstRun } from "../../src/lib/api";

const state = vi.hoisted(() => ({
  firstRun: { data: undefined as unknown, isLoading: false, isError: false, refetch: vi.fn() },
  syncMutate: vi.fn(),
  show: vi.fn(),
}));

vi.mock("../../src/lib/api", () => ({
  useFirstRun: () => state.firstRun,
  useSyncConnection: () => ({ mutate: state.syncMutate, isPending: false }),
  docsUrl: (path: string) => `https://docs.example/v9.9.9/${path}`,
}));
vi.mock("../../src/app/state", () => ({ useToast: () => ({ show: state.show }) }));

import { DemoBanner } from "../../src/components/DemoBanner";
import { FirstRunGuide } from "../../src/components/FirstRunGuide";

const NO_DEMO = { fixture_connections: 0, live_connections: 1, seeding_enabled: false, mixed: false };

function doc(partial: Partial<FirstRun>): FirstRun {
  return {
    demo: NO_DEMO,
    steps: [
      { id: "protect_access", state: "todo", detail: "no access control", action: { kind: "docs", label: "How to protect access", href: "docs/quickstart.md#protect-access", connection_id: null } },
      { id: "encryption_key", state: "done", detail: "key set", action: null },
      { id: "connect", state: "done", detail: "1 live connection(s); all read-only.", action: null },
      { id: "first_sync", state: "attention", detail: "The first sync of gh:acme ended 'failed'", action: { kind: "retry_sync", label: "Retry sync", href: null, connection_id: "gh-acme" } },
      { id: "review_finding", state: "todo", detail: "after the first sync", action: null },
    ],
    target: null,
    complete: false,
    ...partial,
  };
}

function renderGuide(collapsible = false) {
  return render(
    <MemoryRouter>
      <FirstRunGuide collapsible={collapsible} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.firstRun = { data: undefined, isLoading: false, isError: false, refetch: vi.fn() };
  state.syncMutate.mockReset();
  state.show.mockReset();
});

describe("FirstRunGuide", () => {
  it("lists the five steps in order with each state in words, not color alone", () => {
    state.firstRun.data = doc({});
    renderGuide();
    const items = within(screen.getByRole("list")).getAllByRole("listitem");
    expect(items.map((li) => li.getAttribute("data-step"))).toEqual([
      "protect_access", "encryption_key", "connect", "first_sync", "review_finding",
    ]);
    expect(items[0]).toHaveTextContent("1. Protect access");
    expect(items[0]).toHaveTextContent("To do");
    expect(items[1]).toHaveTextContent("Done");
    expect(items[3]).toHaveTextContent("Needs attention");
    expect(screen.getByRole("heading", { name: "First run" })).toBeInTheDocument();
  });

  it("links docs actions to the guide at the running version, in a new tab", () => {
    state.firstRun.data = doc({});
    renderGuide();
    const link = screen.getByRole("link", { name: /How to protect access/ });
    expect(link).toHaveAttribute("href", "https://docs.example/v9.9.9/docs/quickstart.md#protect-access");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer");
  });

  it("retries a failed first sync through the connection's sync and reports a failure", () => {
    state.firstRun.data = doc({});
    state.syncMutate.mockImplementation((_id: string, opts: { onError: (e: Error) => void }) =>
      opts.onError(new Error("unknown connection")),
    );
    renderGuide();
    fireEvent.click(screen.getByRole("button", { name: /Retry sync/ }));
    expect(state.syncMutate).toHaveBeenCalledWith("gh-acme", expect.anything());
    expect(state.show).toHaveBeenCalledWith("unknown connection", "error");
  });

  it("renders an in-app review link as a route and a provider deep link as an external link", () => {
    state.firstRun.data = doc({
      steps: doc({}).steps.map((s) =>
        s.id === "review_finding"
          ? { ...s, state: "done", action: { kind: "review", label: "Review the fix", href: "/repos/gh-acme/api#check-license", connection_id: "gh-acme" } }
          : s,
      ),
    });
    const { unmount } = renderGuide();
    expect(screen.getByRole("link", { name: /Review the fix/ })).toHaveAttribute("href", "/repos/gh-acme/api#check-license");
    unmount();
    state.firstRun.data = doc({
      steps: doc({}).steps.map((s) =>
        s.id === "review_finding"
          ? { ...s, state: "done", action: { kind: "review", label: "Open in the provider", href: "https://ghe.example.com/acme/api/settings", connection_id: "gh-acme" } }
          : s,
      ),
    });
    renderGuide();
    const ext = screen.getByRole("link", { name: /Open in the provider/ });
    expect(ext).toHaveAttribute("href", "https://ghe.example.com/acme/api/settings");
    expect(ext).toHaveAttribute("target", "_blank");
  });

  it("announces loading and offers a retry when the steps cannot be loaded", () => {
    state.firstRun.isLoading = true;
    const { unmount } = renderGuide();
    expect(screen.getByRole("status")).toHaveTextContent("Loading first-run steps");
    unmount();
    state.firstRun.isLoading = false;
    state.firstRun.isError = true;
    renderGuide();
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't load the first-run steps");
    fireEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(state.firstRun.refetch).toHaveBeenCalled();
  });

  it("collapses above a populated fleet but opens itself in a demo", () => {
    state.firstRun.data = doc({});
    const { container, unmount } = renderGuide(true);
    const details = container.querySelector("details");
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    expect(screen.getByText(/2 of 5 steps done/)).toBeInTheDocument();
    unmount();
    state.firstRun.data = doc({ demo: { fixture_connections: 3, live_connections: 0, seeding_enabled: true, mixed: false } });
    const demo = renderGuide(true);
    expect(demo.container.querySelector("details")!.open).toBe(true);
    expect(screen.getByText(/This is the demo/)).toBeInTheDocument();
  });
});

describe("DemoBanner", () => {
  function renderBanner() {
    return render(<DemoBanner />);
  }

  it("is absent on an instance without fixtures", () => {
    state.firstRun.data = doc({});
    renderBanner();
    expect(screen.queryByTestId("demo-banner")).toBeNull();
  });

  it("is absent while the state is unknown (never a guessed banner)", () => {
    renderBanner();
    expect(screen.queryByTestId("demo-banner")).toBeNull();
  });

  it("labels a demo: simulated actions, nothing reaches a provider, how to leave", () => {
    state.firstRun.data = doc({ demo: { fixture_connections: 3, live_connections: 0, seeding_enabled: true, mixed: false } });
    renderBanner();
    const banner = screen.getByRole("note", { name: "Demo data" });
    expect(banner).toHaveTextContent("Demo — simulated data");
    expect(banner).toHaveTextContent("3 connections are fixtures");
    expect(banner).toHaveTextContent("nothing is read from or written to a provider");
    expect(banner).not.toHaveTextContent("mixes");
    expect(within(banner).getByRole("link", { name: /Leave the demo/ })).toHaveAttribute(
      "href",
      "https://docs.example/v9.9.9/docs/quickstart.md#leave-the-demo",
    );
  });

  it("names a mix of fixtures and live connections", () => {
    state.firstRun.data = doc({ demo: { fixture_connections: 3, live_connections: 1, seeding_enabled: true, mixed: true } });
    renderBanner();
    expect(screen.getByRole("note", { name: "Demo data" })).toHaveTextContent(
      "This instance mixes demo fixtures with 1 live connection",
    );
  });
});
