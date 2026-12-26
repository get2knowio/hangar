# Connecting your fleet

This guide takes an empty Hangar instance to a working, **read-only** connection to a
GitHub.com organization, then covers every other way to connect and what each one has (and
has not) been proven to do. It is the operator's reference for permissions: which grant each
signal reads with, and the extra grants each kind of fix needs.

Hangar asks for the least it needs. A new connection is **read-only** unless you choose
otherwise; what it cannot do is listed on its card, and Hangar never prompts you to widen
access.

## Before you start

- Hangar is running with an access mode chosen and a `HANGAR_SECRET_KEY` set (credentials are
  encrypted at rest; the Add-connection dialog says so if it cannot store one).
- You can create a GitHub App on the account or organization you want to watch (organization
  owner, or a user allowed to create Apps).

### Callback reachability

The one-click flow sends your **browser** to GitHub and back. GitHub never connects inbound to
Hangar for it, so an instance reachable only on your LAN or VPN works. Hangar builds the
return URLs from `HANGAR_BASE_URL`, or from the request when it is unset. Behind a
TLS-terminating proxy, set `HANGAR_BASE_URL` to the URL you type in the browser (for example
`https://hangar.example.com`), or the return lands on an internal address. Webhooks are off on
the App Hangar creates, so nothing else needs to be reachable.

## First connection: GitHub.com, read-only, one click

1. **Providers → + Add connection.** Leave the provider on GitHub and the host on
   `https://github.com`. Leave **Writable** unticked.
2. **Connect with GitHub.** Hangar first shows the name of the App it will ask GitHub to create
   (`Hangar (<your Hangar host>) <suffix>`, see [App name](#app-name)) and checks with GitHub
   whether that name is already taken; you can change the name there, or on GitHub's page.
   **Continue to GitHub** posts the App manifest. GitHub shows the App it is about to create,
   with read permissions only (see [Permissions by signal](#permissions-by-signal)). Create it.
   Hangar stores the App's key, encrypted, and sends you to the install page.
   - Hangar refuses to start this step without a usable `HANGAR_SECRET_KEY`: the App would be
     created on GitHub with nowhere to keep its key.
   - To install on an organization rather than your personal account, set
     `HANGAR_GITHUB_APP_PUBLIC=true` **before** this step; a private App installs only on the
     account that owns it.
3. **Install.** Choose the account, then **All repositories** or **Only select repositories**.
   GitHub sends you back to Hangar.
4. **Return to Hangar.** The Providers screen shows the new connection and starts its first
   refresh at once. The card's *Last attempt* updates when it lands; the scheduled poller
   keeps it fresh after that.
5. **Repo selection.** By default the connection watches **everything the installation
   grants**. Narrow it in Hangar with **Manage repos** (see [Selection](#selection-all-a-subset-or-none)),
   or change what the installation grants on GitHub; both are honored.

The card shows: *Read-only*, the capabilities it lacks ("Unavailable: open fix PRs — needs
GitHub App permission `contents: write`, `pull_requests: write`"), and the path it was made
through with its qualification (below).

### App name

GitHub App names are unique across a whole GitHub host (all of github.com, or one GHES
instance) and at most 34 characters. Hangar proposes `Hangar (<host>) <suffix>`: `<host>` is
your Hangar's hostname (shortened to fit) and `<suffix>` is six characters derived from this
instance's URL, the GitHub host and `HANGAR_SECRET_KEY`. The same instance always proposes the
same name; a reinstall with a new key, or a second Hangar behind the same hostname, proposes a
different one. Up to 0.5.1 every install proposed plain `Hangar (<host>)`, so a reinstall
collided with the App the earlier install left behind.

Before you leave Hangar it asks GitHub (`GET /apps/<slug>`, anonymously) whether an App with
that name, or with the old `Hangar (<host>)` name, exists:

- **Found** — a *public* App has the name; GitHub would refuse it. Hangar does not send you
  there: pick another name, or [use the existing App](#when-a-github-app-already-exists).
- **Not found** — inconclusive. GitHub hides *private* Apps (the default for Hangar's Apps) from
  anonymous reads, so one an earlier install left may still exist. If you had one, use it.
- **Couldn't check** — GitHub could not be asked; nothing is assumed.

### Writable connections

Tick **Writable** before **Connect with GitHub** and the manifest additionally asks for the
grants in [Extra grants for each write](#extra-grants-for-each-write). Hangar grants a write
capability only when the **installation actually holds** those permissions: an App you created
read-only earlier and reuse with *Writable* ticked still connects read-only. An App's
permissions are fixed when it is created; change them in the App's settings on GitHub
(Settings → Developer settings → GitHub Apps → *your App* → Permissions), then accept the new
permissions on the installation.

## Permissions by signal

Every check Hangar shows is decided from one of these reads. A credential that lacks a grant
gets `unknown` (with the reason "missing permission") for the checks that row decides, never
a guessed pass or fail. "(unconfirmed)" marks a grant that has not yet been observed on a
real account; it is what the one-click App requests today.

### Permissions by signal

| Signal | Reads | Checks it decides | GitHub App permission | Fine-grained PAT | Classic PAT | Gitea token |
|---|---|---|---|---|---|---|
| Repository metadata | GET /repos/{o}/{r} | `license`, `description`, `default_branch` | `metadata: read` | Metadata: read | repo (public_repo for public repos only) | read:repository |
| Private vulnerability reporting | GET …/private-vulnerability-reporting (public repositories only) | `private_vulnerability_reporting` | `metadata: read` | Metadata: read | repo (public_repo for public repos only) | not available on Gitea |
| Security & analysis settings | GET /repos/{o}/{r} → security_and_analysis (admin-only field) | `secret_scanning` | `administration: read` (unconfirmed) | Administration: read | repo (as a repository admin) | not available on Gitea |
| Files, workflows, tree and releases | GET …/commits/{branch}, …/git/trees, …/git/blobs, …/contents, …/releases/latest | `readme`, `readme_badges`, `security_md`, `contributing`, `codeowners`, `changelog`, `lockfile`, `release_please`, `templates`, `dependabot_updates`, `cooldown`, `pinned_deps`, `binary_artifacts`, `sbom`, `signed_releases`, `release_health`, `dep_review`, `conventional`, `actions_pinned_sha`, `dangerous_workflow`, `ci_tests_on_pr` | `contents: read` | Contents: read | repo (public_repo for public repos only) | read:repository |
| Dependency graph | GET …/dependency-graph/compare/{head}...{head} | `dependency_graph` | `contents: read` (unconfirmed) | Contents: read | repo (public_repo for public repos only) | not available on Gitea |
| Repository administration | GET …/branches/{default}/protection[/required_signatures], …/actions/permissions/workflow, …/vulnerability-alerts, …/automated-security-fixes | `branch_protection`, `signed_commits`, `workflow_permissions`, `dependabot_alerts`, `dependabot_security_updates` | `administration: read` | Administration: read | repo (as a repository admin) | read:repository (repository admin) |
| Code scanning | GET …/code-scanning/analyses | `code_scanning` | `security_events: read` | Code scanning alerts: read | security_events (or repo) | not available on Gitea |
| Workflow runs | GET …/actions/runs | `ci_workflow_green` | `actions: read` | Actions: read | repo (public_repo for public repos only) | read:repository |
| Organization 2FA policy | GET /orgs/{o} → two_factor_requirement_enabled (owners only) | `two_fa` | `members: read` (unconfirmed) | Members: read (organization) | read:org (as an organization owner) | not available on Gitea |
| Pull requests (activity, Hangar's own fix PRs) | GET …/pulls | — (counts shown on repo detail) | `pull_requests: read` | Pull requests: read | repo (public_repo for public repos only) | read:repository |
| Dependabot alert counts | GET …/dependabot/alerts | — (counts shown on repo detail) | `vulnerability_alerts: read` | Dependabot alerts: read | security_events (or repo) | not available on Gitea |

The table is generated from `backend/src/hangar/providers/github/permissions.py`, which also
builds the App manifest; `backend/tests/unit/test_connection_permissions.py` fails if this page
and the code disagree, or if a check has no row. Per-check detection detail is in
[checks.md](checks.md).

### Extra grants for each write

Read-only connections never need these. Fixes stay pull requests (never a push), operator
triggered and audited, whatever the credential could do.

| Capability | Remediation | GitHub App permission | Fine-grained PAT | Classic PAT | Gitea token |
|---|---|---|---|---|---|
| `open_pull_request` | Fix PRs (a file committed on a review branch, then a pull request) | `contents: write`, `pull_requests: write` | Contents: read and write; Pull requests: read and write | repo (public_repo for public repos only) | write:repository |
| `write_settings` | Settings fixes (turn on Dependabot alerts / security updates, private vulnerability reporting) | `administration: write` | Administration: read and write | repo (as a repository admin) | not offered on Gitea (deep-link only) |

No current fix writes under `.github/workflows/`, so no `workflows` permission is requested.

## When things do not go to plan

| What happened | What you see | What to do |
|---|---|---|
| You cancelled on GitHub (closed the tab, pressed Cancel) | Nothing changes in Hangar | Start again from **Add connection**. An App already created for that host is reused; the earlier attempt's link stops working. |
| You are not an org owner, so GitHub *requested* the install | "Installation requested — waiting for an organization owner to approve" | Ask an owner to approve it on GitHub, then run **Connect with GitHub** again. Nothing was created. |
| GitHub returned without an installation | "Couldn't connect to GitHub (installation incomplete)" | Run **Connect with GitHub** again and finish the install. Nothing was created. |
| The credential expired, was revoked, or the App was uninstalled or suspended | Card: **Credential rejected** (hover for when it was first seen); the access posture (`GET /api/v1/access`) counts it under `credentials.rejected` with a `rejected-credentials` warning; the last good data stays, marked stale | **Reconnect** (App connections) or **Replace credential** (tokens), which clears the state at once. Hangar never shows sample data in its place. |
| You connect the same organization again (reconnect) | "Reconnected" — the same card | The connection keeps its id, repo selection and history; its installation and key are updated. |
| You changed the selected repositories on GitHub | "Repository access changed on GitHub — refreshing" | Nothing; Hangar re-reads the installation. A return like this never creates or changes a connection by itself. |
| You remove the connection | The card disappears | Its repos and findings go; **audit entries stay**. For a one-click App, Hangar uninstalls it from that org. For the App's last org Hangar also discards the App's key — but **the App stays on GitHub** (and keeps its name) until you delete it with the link Hangar gives you, or reuse it later with [Use an existing Hangar App](#when-a-github-app-already-exists). |
| GitHub says the App name is already taken | GitHub's create page refuses the name | An App with that name exists — often one an earlier install of Hangar left behind. See [When a GitHub App already exists](#when-a-github-app-already-exists). |

## When a GitHub App already exists

The App lives on GitHub; Hangar holds only its registration and private key. An App outlives
Hangar's copy of it when:

- the Hangar database was wiped or the install deleted without a backup (or the
  `HANGAR_SECRET_KEY` was lost — see [operations](operations/README.md#a-github-app-outlives-its-database));
- the App's last connection was removed, which discards the key but cannot delete the App
  (GitHub has no API for that);
- an earlier attempt created the App on GitHub but never got back to Hangar.

The new install does not know the App, and GitHub refuses to create another with the same name.
Two ways out:

**Use an existing Hangar App** (Add connection → *Use an existing Hangar App*):

1. Open the App's settings on GitHub: Settings → Developer settings → GitHub Apps → *the App*
   (an organization's Apps are under the organization's Settings → Developer settings).
2. Under **Private keys**, choose **Generate a private key**. GitHub downloads a `.pem` file. The
   old key was lost with the old database; you can delete it there.
3. In Hangar, enter the **App ID** shown at the top of that page (a public App's slug also works)
   and choose or paste the `.pem`.
4. Hangar signs an App JWT with the key — for this request, never reusing a token another key
   minted — and reads `GET /app`, which must be the App you named. It
   lists any permission the App lacks — for the checks (those show `unknown` until granted) and,
   with **Writable** ticked, for fixes (the connection stays read-only until granted) — with a
   link to the App's permissions. It stores the key encrypted, exactly as the one-click flow does.
5. **Continue to install on GitHub**, choose the account and repositories, and GitHub returns you
   to Hangar as in the one-click flow. Accounts the App is still installed on show their
   existing installation; save it to come back.

GitHub returns you through the App's **Setup URL**. If the App was made by a Hangar at a
different address, set it (App settings → General) to
`<your Hangar URL>/api/v1/providers/github/app/installed` first; Hangar shows the exact value.
Hangar keeps one App per GitHub host. Adopting a different App replaces the one it holds only
while no connection uses that one; otherwise it refuses and names those connections. Hosts are
compared in one spelling (`https://GHE.example.com:443/` is `https://ghe.example.com`), and only
`http(s)` hosts are accepted.

**A new key for an App Hangar already holds** (the key was lost or leaked): generate one on
GitHub and use the same form. Every connection of that App moves to the new key in the same
step, so no Hangar connection still uses an older key — delete those on GitHub afterwards. The
App's stored webhook and client secrets are kept. Adoptions and key replacements are recorded
in the audit log (never the key).

**An App Hangar holds was deleted on GitHub**: when no connection uses it, **Connect with
GitHub** notices that GitHub refuses its key, forgets it (recorded in the audit log) and offers
to create a new App instead of sending you to install a dead one.

**Or delete it and start fresh**: on the App's settings page, Advanced → *Delete GitHub App*,
then **Connect with GitHub** as usual.

This differs from [bringing your own App](#other-ways-to-connect): there you create and install
the App yourself and paste the installation ID, and Hangar keeps no registration, so it cannot
send you to the install page, add another organization to the App, or uninstall it for you.

## Selection: all, a subset, or none

**Manage repos** on a card sets what that one connection watches:

- **All** — everything the credential can see now **and later**: a repository created or
  granted later appears on the next scheduled sync.
- **A subset** — exactly the repositories you tick. New repositories are not added.
- **None** — nothing is watched or polled; the card says *none*.

Deselecting a repository removes its snapshot and any in-flight fix state from that
connection, so it stops being a fix target; audit entries are kept. A repository the
credential can no longer see (removed from the installation, access revoked) leaves the same
way on the next complete listing — never on a partial one. Selections are per connection: two
connections may each hold a repository called `api`, and changing one never touches the other.

## Other ways to connect

- **Bring your own GitHub App** — create an App yourself with the permissions above, install
  it, then choose *Authentication → GitHub App* in the dialog and paste the App ID,
  installation ID and private key. To reconnect an App Hangar made earlier, use
  [Use an existing Hangar App](#when-a-github-app-already-exists) instead.
- **Personal access token** — fine-grained (preferred; select the repositories and the
  permissions above) or classic. Hangar cannot read a token's scopes, so anything the token
  cannot read shows as `unknown`.
- **GitHub Enterprise Server** — enter your host (`https://ghe.example.com`); the API is
  `<host>/api/v3`. **GitHub Enterprise Cloud with data residency** — enter your tenant
  (`https://acme.ghe.com`); the API is `api.acme.ghe.com`. Both work with the one-click flow,
  an App of your own, or a token.
- **Gitea 1.24** — choose Gitea, enter the instance URL and an access token with
  `read:repository` and `read:organization` (`write:repository` for a writable connection).
  Signals Gitea has no equivalent for report `unknown`.

## Qualification by path

Each path is qualified on its own. Hermetic evidence means automated tests against a stubbed
provider; it proves Hangar's side of the flow, not GitHub's or Gitea's behavior on your
account. Until a real read-only run is recorded in the
[release ledger](release/LEDGER.md), a path is labeled **not verified against a live account**
here and in the app.

### Qualification by path

| Path | What it is | Real read-only run recorded | Hermetic evidence | Note |
|---|---|---|---|---|
| `github-app` | GitHub.com — one-click GitHub App | **not verified against a live account** | `test_github_app_flow.py`, `test_first_connection.py` | Manifest, install return and discovery are proven against a stubbed GitHub; no real read-only run is recorded yet. |
| `github-byo-app` | GitHub — bring your own App (App ID + installation ID + key) | **not verified against a live account** | `test_first_connection.py`, `test_github_live.py` | You create and permission the App yourself; use the table in the guide. |
| `github-pat` | GitHub — personal access token | **not verified against a live account** | `test_first_connection.py`, `test_credential_reuse.py` | Fine-grained or classic; Hangar cannot read a token's scopes, so checks it cannot read stay unknown. |
| `github-ghes` | GitHub Enterprise Server (your host) | **not verified against a live account** | `test_github_app_flow.py`, `test_github_host_derivation.py` | API at <host>/api/v3; no GHES version has been run. |
| `github-ghec-dr` | GitHub Enterprise Cloud with data residency (*.ghe.com) | **not verified against a live account** | `test_first_connection.py`, `test_github_host_derivation.py` | API at api.<tenant>.ghe.com; no tenant has been run. |
| `gitea-1.24` | Gitea 1.24 (self-hosted) | **not verified against a live account** | `test_gitea_interrogate.py`, `test_gitea_contract.py` | A CI job reads a real Gitea 1.24 container (.github/workflows/gitea-live.yml); your own instance is not yet recorded. Other Gitea versions are untested. |

Combinations not listed (another Gitea version, GHES behind a custom CA, a PAT on GHEC data
residency) are untested.

## Qualifying a path (for the owner)

A path becomes *verified* only from a real read-only run on a disposable, authorized account,
recorded in `docs/release/ledger.toml` with the run's date, Hangar revision and provider
version. The owner's runs are tracked in
[#239](https://github.com/get2knowio/hangar/issues/239). Per path:

1. Create two disposable organizations (or a GHES/GHEC/Gitea equivalent), each with a
   repository named `api`, plus one more repository in the first.
2. Connect the first with the path under test, **read-only**, and the second with any path.
3. Record: the permissions GitHub showed (App) or the token's grants; the card after the first
   refresh (repos, *Unavailable* capabilities, path label); the check results for one
   repository, including which are `unknown` and why.
4. Selection: set **none**, then a subset, then **all**; create a new repository and confirm it
   appears on the next scheduled sync only under **all**.
5. Confirm the second organization's `api` is unaffected by each change.
6. Revoke: remove `api` from the installation (or the token's access) and confirm it leaves on
   the next sync; revoke the whole credential and confirm the card says **Credential
   rejected** with the last good data kept and no sample data shown.
7. Reconnect, then remove the connection; confirm audit entries remain.
8. For the one-click path also: cancel once, and (if possible) trigger an install request from
   a non-owner.

Two rows in the permissions table are marked (unconfirmed); step 3 confirms or corrects them.
