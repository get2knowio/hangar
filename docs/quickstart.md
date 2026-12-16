# Hangar quickstart: the first ten minutes

From an empty directory to a running Hangar, with no source checkout. Two small files, one
`.env`, one command. An optional demo lets you look around before you connect anything.

> **Version.** This guide is for **Hangar 0.3.11**. Read it at the tag that matches the image you
> run (`https://github.com/get2knowio/hangar/blob/v<VERSION>/docs/quickstart.md`); the files it
> downloads, the image tag inside them and this page are released together.

## What you need

- Docker Engine with the **Compose v2 plugin, 2.24 or newer** (`docker compose version`).
- `curl` and `openssl` (both preinstalled on macOS and most Linux distributions). On Windows, use
  WSL 2.
- About 300 MB of disk for the image, and ports **8000** (Hangar) and **8001** (the demo) free on
  `127.0.0.1`.

Work in a new, empty directory:

```sh
mkdir hangar && cd hangar
```

## Download the files

<!-- journey:fetch -->
```sh
HANGAR_VERSION=0.3.11
base="https://raw.githubusercontent.com/get2knowio/hangar/v$HANGAR_VERSION/deploy/quickstart"
curl -fsSLO "$base/compose.yaml"
curl -fsSLO "$base/demo.compose.yaml"
```

`compose.yaml` is your real instance. `demo.compose.yaml` is the optional demo. Both pin the
image `ghcr.io/get2knowio/hangar:0.3.11`; set `HANGAR_IMAGE` to override it (for example to pin a
digest).

## Try the demo (optional)

The demo is a **separate** Hangar with fixture data: its own Compose project (`hangar-demo`), its
own container, its own volume and its own port. It reads no `.env`, so it never sees your
encryption key or any credential.

<!-- journey:demo-up -->
```sh
docker compose -f demo.compose.yaml up -d --wait
```

Open <http://127.0.0.1:8001>. The first pull downloads the image (time depends on your network);
after that the demo starts in seconds.

What you are looking at:

- A banner on every screen says **Demo**: every connection is a fixture served by an offline
  simulator. Nothing is read from or written to GitHub, Gitea or any provider.
- Every action you try is labelled **simulated** — "Simulated — demo connection", a
  "Mark merged (simulated)" button, "Simulated fix (demo)" on a score.
- The **First run** panel on the overview points at a failing check. Follow it: open the repo,
  find the check, and look at the safest next action (a deep link, a fix *preview* that writes
  nothing, or the check's guidance).
- The demo has **no access control**; it is published on `127.0.0.1` only.

### Leave the demo

<!-- journey:leave-demo -->
```sh
docker compose -f demo.compose.yaml down -v
```

That removes the demo container **and only the demo's volume** (`hangar-demo_data`). Your real
instance — project `hangar`, volume `hangar_data` — is a different project, so this command cannot
touch it. Never run `down -v` on `compose.yaml` unless you mean to delete your real data.

Do **not** turn on `HANGAR_SEED_DEMO_DATA` on your real instance to get a demo: fixtures would sit
beside your real connections (Hangar labels such an instance as mixed on every screen). If that
has already happened, the clean way out is a fresh volume for the real instance; or set
`HANGAR_SEED_DEMO_DATA=false`, restart, and remove the three demo connections on the Providers
screen (seeding runs only while the flag is on and the instance has no connections).

## Start your real instance

Create `.env` once. It chooses the access mode — Hangar refuses to start without one — and holds
a generated encryption key for the credentials you will store. **Keep this file**: a new key
cannot read credentials stored with the old one.

<!-- journey:env -->
```sh
if [ -e .env ]; then
  echo ".env already exists; keeping it (its key encrypts your stored credentials)"
else
  cat > .env <<EOF
HANGAR_ACCESS_MODE=disabled
HANGAR_SECRET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
EOF
fi
```

No `openssl`? Generate the key with the image itself and paste it into `.env`:
`docker run --rm --entrypoint python ghcr.io/get2knowio/hangar:0.3.11 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.

`disabled` means **no access control**, which is fine on `127.0.0.1` for a first look; the next
section protects it.

<!-- journey:up -->
```sh
docker compose up -d --wait
```

### Health check

<!-- journey:health -->
```sh
curl -fsS http://127.0.0.1:8000/health
echo
```

You should see `{"status":"ok"}`: the process is up (this is what the container's health check
asks). For connection freshness, ask `curl -fsS http://127.0.0.1:8000/api/v1/health`:
`"status":"degraded"` there means a connection has not synced within the stale window
(15 minutes by default) — Hangar is up and serving its last good data; the Providers screen shows
which connection and why.

Open <http://127.0.0.1:8000>. A new instance shows **No repositories yet** and the **First run**
panel: five steps, each marked *Done*, *To do*, *Waiting* or *Needs attention*. The rest of this
guide follows those steps.

## Protect access

Before anyone but you can reach Hangar, replace `HANGAR_ACCESS_MODE=disabled` with a protected
mode and put Hangar behind a TLS reverse proxy:

- `forward-auth` — a reverse proxy (Traefik ForwardAuth with Authentik, or similar) signs the user
  in. Needs `HANGAR_FORWARD_AUTH_ALLOWED_USER` and proxy trust
  (`HANGAR_TRUSTED_PROXY_SECRET` and/or `HANGAR_TRUSTED_PROXY_CIDR`).
- `oidc` — Hangar signs you in with your identity provider. Needs the `HANGAR_OIDC_*` settings,
  an allowlist and `HANGAR_SESSION_SECRET`.

```sh
# .env, forward-auth example (illustrative; values are yours)
HANGAR_ACCESS_MODE=forward-auth
HANGAR_FORWARD_AUTH_ALLOWED_USER=you@example.com
HANGAR_TRUSTED_PROXY_SECRET=<a long random string your proxy sends as X-Hangar-Proxy-Secret>
```

Every variable, with its rules, is in
[`deploy/.env.example`](../deploy/.env.example). Hangar refuses to start when a protected mode
is incomplete and names each missing variable. Apply a change with `docker compose up -d --wait`.

## Encryption key

The `.env` above already holds `HANGAR_SECRET_KEY`. If the First run panel says the key is
missing, add one as shown and restart; Hangar will not store a provider credential without it.

## Connect read-only

Add a connection on the **Providers** screen. Start **read-only**: Hangar then only reads, and
every fix collapses to a deep link into the provider — nothing is written until you deliberately
grant write access later. Give it the smallest scope that covers the repositories you want
(one organization, or an explicit repo list). Which permission backs which signal is described in
[Connecting a provider](connecting.md).

## First sync

A new connection is synced by the scheduled poll (every 5 minutes by default,
`HANGAR_POLL_INTERVAL_SECONDS`). Until a sync finishes, the First run panel shows *Waiting* with a
**Sync now** button that starts it at once. Then the step reads *Done*, or *Needs attention* with
the provider's reason (an expired token, a host Hangar cannot reach) and a **Retry sync** button.
A failed sync never removes data Hangar already has.

## Review a failing check

When the first sync lands, the panel points at one failing check — the most severe one — and the
**safest next action** for it on that connection:

- **Open in the provider** — a deep link to the setting, on a read-only connection;
- **Review the fix** — the fix preview (spec 009) shows the exact PR or settings change and writes
  nothing until you confirm;
- **Read the guidance** — for checks Hangar reports but cannot fix.

## Restart, stop, upgrade

<!-- journey:restart -->
```sh
docker compose restart
docker compose up -d --wait
```

- Stop, keeping data: `docker compose down`.
- Upgrade: download the files again at the new version (repeat "Download the files" with the new
  `HANGAR_VERSION`), then `docker compose up -d --wait`. Read
  [`docs/operations/upgrade-rollback.md`](operations/upgrade-rollback.md) first and take a backup
  ([`docs/operations/backup-restore.md`](operations/backup-restore.md)).

## Troubleshooting

| You see | Meaning | Fix |
|---|---|---|
| `Hangar refuses to start (fail-closed): No access mode is set` | `.env` has no `HANGAR_ACCESS_MODE` | Add `HANGAR_ACCESS_MODE=disabled` (local) or a protected mode, then `docker compose up -d --wait` |
| `curl: (22) The requested URL returned error: 404` while downloading | That version's tag predates these files: they first ship in the release after 0.3.11 | Use a release that includes `deploy/quickstart/` |
| `env file …/.env not found` | You ran `docker compose up` before creating `.env` | Run the `.env` step first |
| `Bind for 127.0.0.1:8000 failed: port is already allocated` | Something else uses port 8000 (or 8001 for the demo) | Stop it, or change the left-hand port in the `ports:` line of the Compose file |
| `unknown flag: --wait` or `name` not allowed | Compose is older than 2.24 | Upgrade Docker Compose |
| `dependency failed to start: container … is unhealthy` | Hangar started but failed its health check | `docker compose logs hangar` names the cause |
| First run panel: **encryption key — To do** | `HANGAR_SECRET_KEY` missing or unreadable | Add the key as above and restart |
| First run panel: **first sync — Needs attention** | The provider refused or could not be reached | Read the reason, fix the credential or host, then **Retry sync** |
| The demo banner says the instance is **mixed** | Demo fixtures live beside real connections | See "Leave the demo" above |
