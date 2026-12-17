# Announcement draft (not posted)

> **Draft. Nothing in this file has been posted, and nothing in the repository posts it.** It is
> frozen with each go/no-go rehearsal (`go_no_go.py freeze`) and posted only after the owner's
> decision record carries an **announce** approval (`docs/release/go-no-go.md`).
>
> Every promise below carries a `<!-- claim: ID -->` marker naming the ledger claim that backs it.
> `python3 scripts/release/go_no_go.py promises docs/release/announcement-draft.md` lists each
> promise whose claim is not `verified`. Before an announce approval, every listed promise is
> either proven (its claim verified) or **deleted from this draft** — never reworded to hide the
> gap. Version numbers and links are filled in from the decision record.

## Hangar X.Y.Z: a self-hosted control plane for your repositories

Hangar is a self-hosted, single-operator control plane for the repositories you own. It runs as
one Docker Compose stack on your own host.

- Start from an empty directory with two files, one `.env` and one command, and try an isolated
  demo first if you like. <!-- claim: FIRST-RUN-QUICKSTART -->
- Hangar refuses to start until you choose how access is protected, and it trusts an identity
  header only from your proxy. <!-- claim: SC-007 -->
- Connect GitHub.com with your own least-privilege GitHub App; a new connection is read-only
  unless you say otherwise. <!-- claim: README-GITHUB-CONNECT --> <!-- claim: CONNECT-LEAST-PRIVILEGE -->
- Every repository gets one hygiene score with an explanation, and a check Hangar cannot decide
  is shown as unknown, never guessed. <!-- claim: SC-002 --> <!-- claim: README-HONEST-UNKNOWN -->
- When a provider is down, you see the last good data, marked as such. <!-- claim: SC-009 -->
- Every fix is a pull request you review and merge yourself, recorded in an audit log; a fix
  counts only when a fresh read of the repository confirms it. <!-- claim: README-PR-FIRST --> <!-- claim: README-REMEDIATION-VERIFIED -->
- Back up, restore and upgrade with documented, rehearsed steps. <!-- claim: OPS-BACKUP-RESTORE --> <!-- claim: OPS-UPGRADE -->
- Every image is signed by the release workflow and pinned by digest. <!-- claim: REL-SIGNATURE -->

**What this release does not include**: everything the adopted scope decision excludes
(`docs/release/LEDGER.md`), including Gitea, Postgres, GitHub Enterprise, bulk writes and agent
fix PRs, which stay experimental or off by default.

Image: `ghcr.io/get2knowio/hangar@sha256:<digest from the decision record>` ·
Quickstart: `docs/quickstart.md` at the release tag · Security: `SECURITY.md`
