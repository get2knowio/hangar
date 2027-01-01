# Contract: Startup gate (`config.validate_startup`)

Refuse = raise `StartupError` (process exits non-zero). Warn = returned warning string.

| # | Configuration | Result |
|---|---|---|
| G1 | neither selector set (or both empty) | refuse; names `HANGAR_ACCESS_MODE` (forward-auth\|oidc\|disabled) and legacy `HANGAR_FORWARD_AUTH` |
| G2 | `HANGAR_ACCESS_MODE` invalid value | refuse (parse error naming the variable) |
| G3 | legacy value not in {enabled, disabled, forward-auth} | refuse naming it |
| G4 | both set, disagree | refuse, ambiguous, names both values |
| G5 | both set, agree | start + `legacy-selector` warning |
| G6 | only legacy set | start + `legacy-selector` warning |
| G7 | disabled, loopback bind | start + `evaluation-mode` warning |
| G8 | disabled on a non-loopback bind, or any mode on a public (non-private) bind, without `HANGAR_ALLOW_PUBLIC_BIND` (a wildcard `0.0.0.0`/`::` bind is public iff an interface it covers has a public address, or the interfaces cannot be read) | refuse |
| G9 | the same, acknowledged | start + `public-bind` warning |
| G10 | forward-auth, no `HANGAR_FORWARD_AUTH_ALLOWED_USER` | refuse |
| G11 | forward-auth, no CIDR and no secret | refuse |
| G12 | forward-auth, CIDR `0.0.0.0/0` or `::/0` | refuse |
| G13 | forward-auth, proxy secret < 32 chars | refuse |
| G14 | forward-auth, CIDR broader than /24 (v4) or /64 (v6), no secret | start + `broad-proxy-cidr` warning |
| G15 | oidc missing issuer / client id / client secret | refuse naming each |
| G16 | oidc, no allowed users and no allowed groups | refuse |
| G17 | oidc, `HANGAR_SESSION_SECRET` unset, < 32 chars, or equal to `HANGAR_SECRET_KEY` | refuse |
| G18 | oidc, CA bundle path not a readable file | refuse |
| G19 | oidc, redirect URL `http://` with secure cookies | refuse |
| G20 | `HANGAR_SECRET_KEY` set, not Fernet, < 32 chars | refuse |
| G21 | `HANGAR_SECRET_KEY` ≥ 32 chars, not Fernet | start + `derived-key` warning |
| G22 | `HANGAR_SECRET_KEY_PREVIOUS` set, `HANGAR_SECRET_KEY` unset | refuse |
| G23 | any configured restriction the mode ignores | start + `ignored-setting` warning per variable |
| G24 | Postgres host without password | refuse (unchanged) |
| G25 | `HANGAR_AGENT_SERVICE_TOKEN` set (non-empty) and < 32 chars, containing a space / control / non-ASCII character, with fewer than 10 distinct characters, starting with the issued-token prefix `hgr_` or matching the issued-token format (the message says to generate a new random value, e.g. `openssl rand -hex 32`), or equal to `HANGAR_SECRET_KEY`, `HANGAR_SECRET_KEY_PREVIOUS`, `HANGAR_SESSION_SECRET`, `HANGAR_TRUSTED_PROXY_SECRET`, `HANGAR_OIDC_CLIENT_SECRET`, `HANGAR_WEBHOOK_SECRET` or `HANGAR_POSTGRES_PASSWORD` | refuse (any mode; the message names variables, never the value) |
| G26 | `HANGAR_FORWARDED_ALLOW_IPS` empty, or not `*` / a comma-separated list of IP addresses and CIDR networks (host bits clear); `*` mixed with other entries | refuse (any mode; names the unusable entries) |
| G27 | `HANGAR_AGENT_AUTH` set (non-empty) to anything but `tokens` / `platform` (case-insensitive); or `platform` without `HANGAR_AGENT_SERVICE_TOKEN` (in platform mode the service token is the only agent credential) | refuse (any mode; names the variables, never a value) |
| G28 | `HANGAR_AGENT_AUTH=platform` without `HANGAR_AGENT_PLATFORM_PEERS` (in platform mode the agent paths answer only those direct peers); or `HANGAR_AGENT_PLATFORM_PEERS` set (non-empty) to anything but a comma-separated list of IP addresses and CIDR networks (host bits clear; IPv4-mapped entries read as IPv4) and/or `local` — `*`, an empty entry, a malformed entry, or a list covering every address once collapsed per IP version (`0.0.0.0/0`, `::/0`, `0.0.0.0/1,128.0.0.0/1`, or an IPv6 network holding all of `::ffff:0:0/96`, i.e. every IPv4 address); or `local` when the container's interfaces cannot be read or parsed (rtnetlink addresses, `/proc/net/route`, `/proc/net/if_inet6`, `/proc/net/ipv6_route`; not Linux) or name no non-loopback network; or `HANGAR_AGENT_PLATFORM_HOST_CHECK` set to anything but `self` / `off`; or platform mode with the Host check on (`self`, the default) when the container's own addresses cannot be read or there are none | refuse (any mode for a malformed value or an unusable `local`; names the variables and the unusable entries) |

The launcher (`python -m hangar`) binds exactly `HANGAR_HOST:HANGAR_PORT`, so G8/G9 evaluate the
real bind.
