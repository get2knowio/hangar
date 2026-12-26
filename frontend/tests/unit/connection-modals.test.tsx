/* The Add-connection modal offers the one-click "Connect with GitHub" path: a preflight that
   names the App and checks GitHub for a name clash, then a link to the App-manifest start
   endpoint carrying the chosen GitHub host. Guards #25's frontend entry, and the 0.5.1 owner
   report (an App left on GitHub by an earlier install made the default name a refusal). */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const addMutate = vi.hoisted(() => vi.fn());
const removeMutate = vi.hoisted(() => vi.fn());
// Mutable providers payload so a test can inject an existing App registration.
const providersData = vi.hoisted(
  () => ({ current: { connections: [], app_registrations: [] } }) as {
    current: { connections: unknown[]; app_registrations: unknown[] };
  },
);

// Mutable access posture (GET /access) so a test can model a missing key / ignored settings.
const accessData = vi.hoisted(() => ({ current: undefined as unknown }));

// The preflight answer (GET /providers/github/app/preflight) and the existing-App mutation.
const preflightAnswer = vi.hoisted(() => ({ current: undefined as unknown }));
const preflightMutate = vi.hoisted(() => vi.fn());
const adoptState = vi.hoisted(
  () => ({ current: { data: undefined, isError: false, error: null } }) as {
    current: { data: unknown; isError: boolean; error: unknown };
  },
);
const adoptMutate = vi.hoisted(() => vi.fn());

vi.mock("../../src/lib/api", () => ({
  useAccess: () => ({ data: accessData.current, isError: false }),
  useAddConnection: () => ({ mutate: addMutate, isPending: false }),
  useProviders: () => ({ data: providersData.current }),
  useConnectionRepos: () => ({ data: null, isLoading: false, isError: false }),
  useSetConnectionRepos: () => ({ mutate: vi.fn(), isPending: false }),
  useSyncConnection: () => ({ mutate: vi.fn(), isPending: false, variables: undefined }),
  useRemoveConnection: () => ({ mutate: removeMutate, isPending: false }),
  useReplaceCredential: () => ({ mutate: vi.fn(), isPending: false }),
  useAppPreflight: () => ({ mutate: preflightMutate, isPending: false, isError: false, error: null }),
  useUseExistingApp: () => ({ mutate: adoptMutate, isPending: false, ...adoptState.current }),
  docsUrl: (path: string) => `https://docs.test/${path}`,
}));
vi.mock("../../src/app/state", () => ({ useToast: () => ({ show: vi.fn() }) }));

import { AddConnectionModal, RemoveConnectionModal } from "../../src/components/ConnectionModals";

function preflight(over: Record<string, unknown> = {}) {
  return {
    base_url: "https://github.com",
    app_name: "Hangar (hangar.lan) 3f9a1c",
    name_check: { name: "Hangar (hangar.lan) 3f9a1c", slug: "hangar-hangar-lan-3f9a1c", status: "no_public_app", app_url: null },
    legacy_name_check: { name: "Hangar (hangar.lan)", slug: "hangar-hangar-lan", status: "no_public_app", app_url: null },
    registration: null,
    can_store: true,
    apps_settings_url: "https://github.com/settings/apps",
    ...over,
  };
}

beforeEach(() => {
  addMutate.mockClear();
  removeMutate.mockReset();
  adoptMutate.mockReset();
  providersData.current = { connections: [], app_registrations: [] };
  accessData.current = undefined;
  preflightAnswer.current = preflight();
  adoptState.current = { data: undefined, isError: false, error: null };
  preflightMutate.mockReset();
  preflightMutate.mockImplementation((vars: { baseUrl: string; name?: string }, opts) => {
    const answer = preflightAnswer.current as Record<string, unknown>;
    const named = vars.name
      ? { app_name: vars.name, name_check: { name: vars.name, slug: "x", status: "no_public_app", app_url: null } }
      : {};
    opts?.onSuccess?.({ ...answer, base_url: vars.baseUrl, ...named });
  });
});

function renderModal() {
  render(<AddConnectionModal onClose={vi.fn()} onAdded={vi.fn()} />);
}

const connectButton = () => screen.queryByRole("button", { name: /connect with github/i });
const continueLink = () => screen.queryByRole("link", { name: /continue to github/i });

function startOneClick() {
  fireEvent.click(connectButton()!);
}

describe("AddConnectionModal — Connect with GitHub", () => {
  it("checks first, names the App, then links to the manifest start read-only by default (spec 013 D1)", () => {
    renderModal();
    startOneClick();
    expect(preflightMutate).toHaveBeenCalledWith(
      { baseUrl: "https://github.com", name: undefined },
      expect.anything(),
    );
    expect(screen.getByTestId("app-preflight")).toHaveTextContent(
      "create an App named Hangar (hangar.lan) 3f9a1c",
    );
    expect(screen.getByTestId("app-preflight")).toHaveTextContent(/edit the name on GitHub/i);
    expect(continueLink()).toHaveAttribute(
      "href",
      "/api/v1/providers/github/app/new?base_url=https%3A%2F%2Fgithub.com&writable=false&name=Hangar%20(hangar.lan)%203f9a1c",
    );
  });

  it("asks for write grants only when Writable is ticked", () => {
    renderModal();
    fireEvent.click(screen.getByRole("checkbox", { name: /writable/i }));
    startOneClick();
    expect(continueLink()).toHaveAttribute(
      "href",
      "/api/v1/providers/github/app/new?base_url=https%3A%2F%2Fgithub.com&writable=true&name=Hangar%20(hangar.lan)%203f9a1c",
    );
  });

  it("defaults the GitHub host field to github.com", () => {
    renderModal();
    expect(screen.getByPlaceholderText("https://github.com")).toHaveValue("https://github.com");
  });

  it("carries an enterprise host into the preflight and the start URL", () => {
    renderModal();
    fireEvent.change(screen.getByPlaceholderText("https://github.com"), {
      target: { value: "https://ghe.example.com/" },
    });
    startOneClick();
    expect(preflightMutate.mock.calls[0][0].baseUrl).toBe("https://ghe.example.com");
    expect(continueLink()?.getAttribute("href")).toContain(
      "base_url=https%3A%2F%2Fghe.example.com",
    );
  });

  it("never says a 404 means the name is free (private Apps are hidden)", () => {
    renderModal();
    startOneClick();
    expect(screen.getByTestId("app-preflight")).toHaveTextContent(/hides private Apps/i);
  });

  it("stops before GitHub when a public App already has the name, and offers the alternatives", () => {
    preflightAnswer.current = preflight({
      name_check: {
        name: "Hangar (hangar.lan) 3f9a1c", slug: "hangar-hangar-lan-3f9a1c",
        status: "public_app_exists", app_url: "https://github.com/apps/hangar-hangar-lan-3f9a1c",
      },
    });
    renderModal();
    startOneClick();
    expect(screen.getByRole("alert")).toHaveTextContent(/GitHub already has a public App named/);
    expect(continueLink()).toBeNull();
    expect(screen.getAllByRole("button", { name: /use an existing hangar app/i }).length).toBeGreaterThan(0);

    // A different name is re-checked and then carried into the manifest start.
    fireEvent.change(screen.getByLabelText("App name"), { target: { value: "Hangar homelab" } });
    expect(screen.getByText(/check the new name before continuing/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /check name/i }));
    expect(preflightMutate).toHaveBeenLastCalledWith(
      { baseUrl: "https://github.com", name: "Hangar homelab" },
      expect.anything(),
    );
    expect(continueLink()).toHaveAttribute(
      "href",
      "/api/v1/providers/github/app/new?base_url=https%3A%2F%2Fgithub.com&writable=false&name=Hangar%20homelab",
    );
  });

  it("points at the App an earlier install left behind", () => {
    preflightAnswer.current = preflight({
      legacy_name_check: {
        name: "Hangar (hangar.lan)", slug: "hangar-hangar-lan", status: "public_app_exists",
        app_url: "https://github.com/apps/hangar-hangar-lan",
      },
    });
    renderModal();
    startOneClick();
    expect(screen.getByRole("alert")).toHaveTextContent(/name earlier Hangar versions used/);
    expect(screen.getByRole("link", { name: /how this works/i })).toHaveAttribute(
      "href",
      "https://docs.test/docs/connecting.md#when-a-github-app-already-exists",
    );
  });

  it("refuses to send the operator to GitHub when nothing could be stored", () => {
    preflightAnswer.current = preflight({ can_store: false });
    renderModal();
    startOneClick();
    expect(screen.getByRole("alert")).toHaveTextContent(/HANGAR_SECRET_KEY/);
    expect(continueLink()).toBeNull();
  });

  it("links straight to install when Hangar already holds an App for the host", () => {
    providersData.current = {
      connections: [],
      app_registrations: [{ base_url: "https://github.com", slug: "hangar-hola", app_id: "123" }],
    };
    renderModal();
    expect(screen.getByRole("link", { name: /connect with github/i })).toHaveAttribute(
      "href",
      "/api/v1/providers/github/app/new?base_url=https%3A%2F%2Fgithub.com&writable=false",
    );
    // The way out when that App is gone or another is wanted (PR #300 review): the backend
    // accepts a different App only while no connection uses the registered one.
    expect(screen.getByText(/allowed while no connection uses this one/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /use an existing hangar app/i })).toBeInTheDocument();
  });

  it("hides the GitHub-only Connect path for a Gitea connection", () => {
    renderModal();
    // First combobox is the Provider selector.
    const provider = screen.getAllByRole("combobox")[0];
    fireEvent.change(provider, { target: { value: "gitea" } });
    expect(connectButton()).toBeNull();
  });
});

describe("AddConnectionModal — App reuse notice", () => {
  it("notes an already-registered App for the host (connecting reuses it), with no forget button", () => {
    providersData.current = {
      connections: [],
      app_registrations: [{ base_url: "https://github.com", slug: "hangar-hola", app_id: "123" }],
    };
    render(<AddConnectionModal onClose={vi.fn()} onAdded={vi.fn()} />);

    expect(screen.getByText(/already registered/i)).toBeInTheDocument();
    expect(screen.getByText(/hangar-hola/)).toBeInTheDocument();
    // The old App-wide "forget" affordance is gone — teardown happens via row Remove now.
    expect(screen.queryByRole("button", { name: /forget/i })).toBeNull();
  });

  it("shows no reuse notice when no App is registered for the host", () => {
    render(<AddConnectionModal onClose={vi.fn()} onAdded={vi.fn()} />);
    expect(screen.queryByText(/already registered/i)).toBeNull();
  });
});

describe("AddConnectionModal — Use an existing Hangar App", () => {
  function openForm() {
    renderModal();
    fireEvent.click(screen.getByRole("button", { name: /use an existing hangar app/i }));
  }

  it("explains how to get a key and deep-links to the App's settings", () => {
    openForm();
    const form = screen.getByTestId("existing-app-form");
    expect(form).toHaveTextContent(/Generate a private key/);
    expect(screen.getByRole("link", { name: /your github apps/i })).toHaveAttribute(
      "href",
      "https://github.com/settings/apps",
    );
    fireEvent.change(screen.getByLabelText(/App ID/), { target: { value: "hangar-hangar-lan" } });
    expect(screen.getByRole("link", { name: /your github apps/i })).toHaveAttribute(
      "href",
      "https://github.com/settings/apps/hangar-hangar-lan",
    );
  });

  it("sends the App and the pasted key, then waits for both", () => {
    openForm();
    const verify = screen.getByRole("button", { name: /verify and continue/i });
    expect(verify).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/App ID/), { target: { value: " 4471 " } });
    fireEvent.change(screen.getByLabelText("Private key"), {
      target: { value: "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----" },
    });
    fireEvent.click(verify);
    expect(adoptMutate).toHaveBeenCalledWith({
      base_url: "https://github.com",
      app: "4471",
      private_key: "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
      writable: false,
    });
  });

  it("reads an uploaded .pem file into the key", async () => {
    openForm();
    const file = new File(["-----BEGIN KEY-----\nzzz\n-----END KEY-----\n"], "app.pem");
    fireEvent.change(screen.getByLabelText("Private key file"), { target: { files: [file] } });
    await waitFor(() =>
      expect(screen.getByLabelText("Private key")).toHaveValue(
        "-----BEGIN KEY-----\nzzz\n-----END KEY-----\n",
      ),
    );
  });

  it("shows GitHub's refusal without leaving the form", () => {
    adoptState.current = { data: undefined, isError: true, error: new Error("GitHub did not accept this key for that App.") };
    openForm();
    expect(screen.getByRole("alert")).toHaveTextContent("GitHub did not accept this key");
  });

  it("reports the App's permission gaps and continues to GitHub's install page", () => {
    adoptState.current = {
      isError: false,
      error: null,
      data: {
        app_id: "4471", slug: "hangar-hangar-lan", name: "Hangar (hangar.lan)", owner: "paul",
        install_url: "https://github.com/apps/hangar-hangar-lan/installations/new?state=s1",
        settings_url: "https://github.com/settings/apps/hangar-hangar-lan",
        expected_setup_url: "http://hangar.lan/api/v1/providers/github/app/installed",
        missing_permissions: [
          { permission: "actions", needed: "read", granted: null, for_writes: false },
          { permission: "contents", needed: "write", granted: "read", for_writes: true },
        ],
        replaced_key: false,
      },
    };
    openForm();
    const done = screen.getByTestId("existing-app-verified");
    expect(done).toHaveTextContent("Verified Hangar (hangar.lan)");
    expect(screen.getByRole("alert")).toHaveTextContent("Missing for checks (those checks show unknown until granted): actions: read.");
    expect(screen.getByRole("alert")).toHaveTextContent("Missing for writes (the connection stays read-only until granted): contents: write.");
    expect(screen.getByRole("link", { name: /edit the app’s permissions/i })).toHaveAttribute(
      "href",
      "https://github.com/settings/apps/hangar-hangar-lan/permissions",
    );
    expect(done).toHaveTextContent("http://hangar.lan/api/v1/providers/github/app/installed");
    expect(screen.getByRole("link", { name: /continue to install on github/i })).toHaveAttribute(
      "href",
      "https://github.com/apps/hangar-hangar-lan/installations/new?state=s1",
    );
  });
});

describe("AddConnectionModal — re-keyed App", () => {
  it("says which connections moved to the new key and which unused App was replaced", () => {
    adoptState.current = {
      isError: false,
      error: null,
      data: {
        app_id: "4471", slug: "hangar-x", name: "Hangar X", owner: null,
        install_url: "https://github.com/apps/hangar-x/installations/new?state=s1",
        settings_url: "https://github.com/settings/apps/hangar-x",
        expected_setup_url: "http://hangar.lan/api/v1/providers/github/app/installed",
        missing_permissions: [],
        replaced_key: true,
        rekeyed_connections: ["gh:org-a", "gh:org-b"],
        replaced_app: { slug: "gone-app", app_id: "1" },
      },
    };
    renderModal();
    fireEvent.click(screen.getByRole("button", { name: /use an existing hangar app/i }));
    const done = screen.getByTestId("existing-app-verified");
    expect(done).toHaveTextContent("Every connection that used this App (gh:org-a, gh:org-b) now uses the new key.");
    expect(done).toHaveTextContent("It replaces gone-app, which no connection used.");
    expect(done).toHaveTextContent("No Hangar connection uses its older private keys any more");
  });
});

describe("AddConnectionModal — typed hosts never become links unchecked (CodeQL js/xss-through-dom)", () => {
  function openForm() {
    renderModal();
    fireEvent.click(screen.getByRole("button", { name: /use an existing hangar app/i }));
  }

  it.each([
    "javascript:alert(1)//",
    "data:text/html,<script>alert(1)</script>",
    "https://user:pw@ghe.example.com",
    "ghe.example.com",
  ])("falls back to github.com for %s", (typed) => {
    renderModal();
    fireEvent.change(screen.getByPlaceholderText("https://github.com"), { target: { value: typed } });
    fireEvent.click(screen.getByRole("button", { name: /use an existing hangar app/i }));
    fireEvent.change(screen.getByLabelText(/App ID/), { target: { value: "<img src=x onerror=alert(1)>" } });
    const link = screen.getByRole("link", { name: /your github apps/i });
    expect(link).toHaveAttribute("href", "https://github.com/settings/apps");
  });

  it("builds the settings link from the canonical host and a slug-shaped App only", () => {
    openForm();
    fireEvent.change(screen.getByPlaceholderText("https://github.com"), {
      target: { value: "HTTPS://GHE.Example.com:443/" },
    });
    fireEvent.change(screen.getByLabelText(/App ID/), { target: { value: "My-App" } });
    expect(screen.getByRole("link", { name: /your github apps/i })).toHaveAttribute(
      "href",
      "https://ghe.example.com/settings/apps/my-app",
    );
  });

  it("matches a registration stored in another spelling of the host", () => {
    providersData.current = {
      connections: [],
      app_registrations: [{ base_url: "https://GHE.example.com/", slug: "hangar-x", app_id: "9" }],
    };
    renderModal();
    fireEvent.change(screen.getByPlaceholderText("https://github.com"), {
      target: { value: "https://ghe.example.com" },
    });
    expect(screen.getByText(/already registered/i)).toBeInTheDocument();
    // A way out when that App is gone or another is wanted.
    fireEvent.click(screen.getByRole("button", { name: /use an existing hangar app/i }));
    expect(screen.getByTestId("existing-app-form")).toBeInTheDocument();
  });
});

describe("RemoveConnectionModal", () => {
  it("deletes the connection by id on confirm", () => {
    render(
      <RemoveConnectionModal connectionId="gh-org" connectionLabel="gh:org" onClose={vi.fn()} />,
    );
    // The confirm names the connection and spells out that audit is kept.
    expect(screen.getByText(/remove “gh:org”\?/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^remove$/i }));
    expect(removeMutate).toHaveBeenCalledWith("gh-org", expect.anything());
  });

  it("surfaces the delete-App deep link when the last org of an App is removed", () => {
    // The backend reports app_forgotten + a delete link on the final row's removal.
    removeMutate.mockImplementation((_id, opts) =>
      opts?.onSuccess?.({
        org: "org",
        removed: true,
        uninstalled: true,
        app_forgotten: true,
        delete_app_url: "https://github.com/settings/apps/hangar-hola/advanced",
      }),
    );
    render(
      <RemoveConnectionModal connectionId="gh-org" connectionLabel="gh:org" onClose={vi.fn()} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /^remove$/i }));

    const link = screen.getByRole("link", { name: /delete the app on github/i });
    expect(link).toHaveAttribute(
      "href",
      "https://github.com/settings/apps/hangar-hola/advanced",
    );
    // It is plain that the App outlives the removal, and how to come back to it.
    expect(screen.getByText(/the app itself still exists on github/i)).toBeInTheDocument();
    expect(screen.getByText(/use an existing hangar app/i)).toBeInTheDocument();
  });

  it("closes immediately when there's no GitHub step left (non-last / non-App removal)", () => {
    const onClose = vi.fn();
    removeMutate.mockImplementation((_id, opts) =>
      opts?.onSuccess?.({ org: "org", removed: true, uninstalled: true, app_forgotten: false }),
    );
    render(
      <RemoveConnectionModal connectionId="gh-org" connectionLabel="gh:org" onClose={onClose} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /^remove$/i }));
    expect(onClose).toHaveBeenCalled();
    expect(screen.queryByText(/one step left on github/i)).toBeNull();
  });

  it("closes without deleting when cancelled", () => {
    const onClose = vi.fn();
    render(
      <RemoveConnectionModal connectionId="gh-org" connectionLabel="gh:org" onClose={onClose} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(removeMutate).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });
});

describe("AddConnectionModal — Gitea", () => {
  function selectGitea() {
    render(<AddConnectionModal onClose={vi.fn()} onAdded={vi.fn()} />);
    fireEvent.change(screen.getAllByRole("combobox")[0], { target: { value: "gitea" } });
  }

  it("shows a Gitea instance URL field, defaulted empty (no github.com inherited)", () => {
    selectGitea();
    expect(screen.getByPlaceholderText("https://gitea.example.com")).toHaveValue("");
  });

  it("blocks submit until a valid instance URL is entered, then sends it as base_url", () => {
    selectGitea();
    fireEvent.change(screen.getByPlaceholderText("gh:my-org"), { target: { value: "gitea:acme" } });

    const addBtn = screen.getByRole("button", { name: /add connection/i });
    // No instance URL yet → submit is gated.
    fireEvent.click(addBtn);
    expect(addMutate).not.toHaveBeenCalled();

    fireEvent.change(screen.getByPlaceholderText("https://gitea.example.com"), {
      target: { value: "https://gitea.example.com" },
    });
    fireEvent.change(screen.getByPlaceholderText("ghp_…"), { target: { value: "gitea-token" } });
    fireEvent.click(addBtn);

    expect(addMutate).toHaveBeenCalledTimes(1);
    const body = addMutate.mock.calls[0][0];
    expect(body).toMatchObject({
      provider_type: "gitea",
      base_url: "https://gitea.example.com",
      owner: "acme",
    });
  });
});

function posture(overrides: Record<string, unknown> = {}) {
  return {
    mode: "disabled",
    selector: "HANGAR_ACCESS_MODE",
    evaluation: true,
    bind: { host: "127.0.0.1", public: false, public_bind_allowed: false },
    identity: { allowed_users: [], allowed_groups: [], user_header: null },
    proxy_trust: { cidrs: [], secret_configured: false },
    oidc: null,
    encryption: { status: "fernet", previous_configured: false, can_store: true },
    credentials: { ok: 0, missing: 0, unreadable: 0, demo: 0 },
    ignored: [],
    warnings: [],
    ...overrides,
  };
}

describe("AddConnectionModal — spec 003 credential and access guards", () => {
  function fillLabel() {
    fireEvent.change(screen.getByPlaceholderText("gh:my-org"), { target: { value: "gh:acme" } });
  }

  it("refuses to submit a connection without a credential (#205: no credential-less live connection)", () => {
    renderModal();
    fillLabel();
    fireEvent.click(screen.getByRole("button", { name: /add connection/i }));
    expect(addMutate).not.toHaveBeenCalled();
    expect(screen.getByText(/a connection requires a credential/i)).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("ghp_…"), { target: { value: "ghp_x" } });
    fireEvent.click(screen.getByRole("button", { name: /add connection/i }));
    expect(addMutate).toHaveBeenCalledTimes(1);
  });

  it("blocks submit and says why when no usable encryption key is configured", () => {
    accessData.current = posture({
      encryption: { status: "missing", previous_configured: false, can_store: false },
    });
    renderModal();
    fillLabel();
    fireEvent.change(screen.getByPlaceholderText("ghp_…"), { target: { value: "ghp_x" } });
    fireEvent.click(screen.getByRole("button", { name: /add connection/i }));
    expect(addMutate).not.toHaveBeenCalled();
    expect(screen.getByText(/cannot store credentials/i)).toBeInTheDocument();
  });

  it("names ignored restrictions and posture warnings before the provider is connected", () => {
    accessData.current = posture({
      ignored: ["HANGAR_FORWARD_AUTH_ALLOWED_USER"],
      warnings: [
        {
          code: "ignored-setting",
          message: "HANGAR_FORWARD_AUTH_ALLOWED_USER is set but not enforced in disabled mode",
        },
      ],
    });
    renderModal();
    const box = screen.getByLabelText("Access before connecting");
    expect(box).toHaveTextContent("disabled (evaluation)");
    expect(box).toHaveTextContent("Not enforced in this mode: HANGAR_FORWARD_AUTH_ALLOWED_USER");
    expect(screen.getByLabelText("Access warnings")).toHaveTextContent("not enforced in disabled mode");
  });
});
