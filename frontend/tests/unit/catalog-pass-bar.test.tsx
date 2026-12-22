/* Spec 018 review finding 5: the catalog's per-check pass bar counts passes out of the repos the
   check APPLIES to. A repo it does not apply to is neither a pass nor a miss, so it must not
   drag the bar down (5 repos, 3 not applicable, 2 passing is 2/2 = 100%, not 2/5 = 40%); the
   not-applicable count is shown beside it. */

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

const catalogData = vi.hoisted(() => ({
  current: {
    enabled_count: 2,
    total_count: 2,
    groups: [
      {
        group: "Supply chain",
        checks: [
          {
            id: "pinned_deps",
            label: "Base images pinned by digest",
            tier_label: "Report",
            enabled: true,
            has_target: false,
            target: null,
            pass_count: 2,
            repo_count: 5,
            not_applicable_count: 3,
            applies_when: { any_of: ["has_dockerfile"], description: "repositories with a Dockerfile" },
          },
          {
            id: "lockfile",
            label: "Lockfile committed",
            tier_label: "Report",
            enabled: true,
            has_target: false,
            target: null,
            pass_count: 0,
            repo_count: 2,
            not_applicable_count: 2,
            applies_when: { any_of: ["package_manifest"], description: "repositories with a package manifest" },
          },
        ],
      },
    ],
  } as unknown,
}));

vi.mock("../../src/lib/api", () => ({
  useCatalog: () => ({ data: catalogData.current, isLoading: false, isError: false, refetch: vi.fn() }),
  usePolicyPatch: () => ({ mutate: vi.fn() }),
  useScoreHistory: () => ({ data: { events: [] } }),
  useScorecard: () => ({ data: { rows: [] } }),
}));

import { Catalog } from "../../src/screens/Catalog";

function renderCatalog() {
  render(
    <MemoryRouter>
      <Catalog />
    </MemoryRouter>,
  );
}

describe("Catalog — pass bar over the repos a check applies to", () => {
  it("leaves not-applicable repos out of the denominator and names them", () => {
    renderCatalog();
    expect(screen.getByTestId("pass-count-pinned_deps")).toHaveTextContent("2/2");
    expect(screen.getByTestId("pass-count-pinned_deps")).toHaveAttribute(
      "title",
      "passes on 2 of the 2 repos it applies to",
    );
    expect(screen.getByTestId("not-applicable-pinned_deps")).toHaveTextContent("3 n/a");
    expect(screen.getByTestId("pass-bar-pinned_deps")).toHaveStyle({ width: "100%" });
  });

  it("shows nothing measured, not 0% or 100%, when the check applies to no repo", () => {
    renderCatalog();
    expect(screen.getByTestId("pass-count-lockfile")).toHaveTextContent("0/0");
    expect(screen.getByTestId("not-applicable-lockfile")).toHaveTextContent("2 n/a");
    expect(screen.getByTestId("pass-bar-lockfile")).toHaveStyle({ width: "0%" });
  });
});
