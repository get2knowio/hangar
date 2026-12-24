# Security Policy

Hangar is a self-hosted, single-operator control plane. It holds provider credentials
(encrypted at rest with a Fernet key) and runs fail-closed behind your own reverse proxy or
identity provider, so security reports are taken seriously. How Hangar protects what it holds
is described in the [operator guide](docs/operator-guide.md#authentication) and
[data stored and sent](docs/operator-guide.md#data-stored-and-data-sent).

## Supported versions

Hangar is a **pre-1.0 beta**.

- Security fixes ship only in a **new release** on the highest stable version line. There
  are no backports to older lines.
- Reproduce a report against the **newest release**, and name it by version and digest
  (`ghcr.io/get2knowio/hangar:<version>@sha256:…`), not by the `latest` tag: a moving tag
  changes under you ([known limitations](docs/known-limitations.md#releases-and-images)).
- The newest release is **0.5.1**
  (`ghcr.io/get2knowio/hangar:0.5.1@sha256:1ff0ebd2b95aae85a1fbfffcdb9f52bde52a4bfce2e594d77a13a5022fd490b1`),
  built, signed and promoted by the gated release pipeline, as 0.4.0 and 0.5.0 were before it; how to
  verify its signature and provenance is in [image verification](docs/release/image-verification.md).
  0.3.11 and every earlier image were published before that pipeline and carry no signature
  or provenance. A report against `main` is welcome too: say which commit.

| Version | Security fixes |
|---|---|
| Newest stable release (today 0.5.1) and `main` | yes, in the next release |
| Anything older | no; upgrade |

## Reporting a vulnerability

**Do not open a public issue, discussion or pull request for a security problem.**

**Intended channel: GitHub private vulnerability reporting.** Use *Report a vulnerability* on
the repository's [Security tab](https://github.com/get2knowio/hangar/security). **As of
2026-12-16 it is not enabled**: an anonymous
`GET https://api.github.com/repos/get2knowio/hangar/private-vulnerability-reporting` returns
`{"enabled": false}`. Enabling it is an owner action, tracked in
[#237](https://github.com/get2knowio/hangar/issues/237). Run the same request to see the
current state.

**While it is not enabled**, open a
[**Security contact request**](https://github.com/get2knowio/hangar/issues/new?template=security_contact.yml).
That form asks for **no details**: no description, no affected component, no proof of concept.
It only tells the maintainer that you need a private channel. The maintainer then opens one
(for example a draft security advisory with you as a collaborator), and you send the details
there.

Once you have a private channel, include:

- the affected version or image digest, or the commit on `main`;
- the access mode (`forward-auth`, `oidc`, `disabled`) and the provider involved;
- a description of the issue and its impact;
- steps to reproduce or a proof of concept;
- any suggested remediation.

Redact your own secrets even in a private report: tokens, private keys, webhook and client
secrets, session cookies and `HANGAR_SECRET_KEY` are never needed. The access posture from
`GET /api/v1/access` is secret-free and is useful context.

## What to expect

- **Acknowledgment: a target of 7 days** from the report reaching a private channel. Who meets
  that target has **not been named yet**; it is an open owner decision, tracked in
  [#237](https://github.com/get2knowio/hangar/issues/237) and recorded as unverified in the
  release ledger (claim `SECURITY-ACK`). Until it is decided, treat the seven days as an
  intention, not a commitment.
- A fix ships as a new release with a CHANGELOG entry. Reporters who wish to be named are
  credited in the advisory.

## Scope

In scope: the Hangar backend and frontend, the published container image, the example
deployment stack under `deploy/`, and the scripts under `scripts/` that the docs tell operators
to run (backup, restore, release verification).

Out of scope: vulnerabilities in upstream dependencies or in GitHub, Gitea or your identity
provider themselves (report those upstream), and issues that need a deployment that ignores
the operator guide's hardening. Examples: `disabled` mode exposed to a network, a
`HANGAR_TRUSTED_PROXY_CIDR` that includes untrusted hosts, or `HANGAR_OIDC_VERIFY_SSL=false`.
