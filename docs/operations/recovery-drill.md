# Recovery drill and replacement-host recovery

## The isolation switch: `HANGAR_ISOLATE_PROVIDERS`

A drill restores a **production** backup, so the drill instance holds real, decryptable
provider credentials. `HANGAR_ISOLATE_PROVIDERS=true` keeps it from acting on them:

- Every provider operation for a **live** (non-demo) connection is refused with **409**, with a message naming the setting. This covers sync, a single remediation, bulk remediation (each live target is excluded from the plan as `credential_unavailable`), merges, repo listing and selection checks. All of them go through the one provider factory, which refuses.
- The GitHub App flow (`/api/v1/providers/github/app/*`) and connection removal (`DELETE /api/v1/providers/{id}`, which would revoke a token at the provider) are refused with 409.
- The background sync scheduler does not start (`startup.provider_isolation` warning in the log).
- The access panel shows a `provider-isolation` warning.
- Demo connections keep working, so the UI and the audit path can be exercised.

The switch **adds** refusals and changes no access gate: the access mode, proxy trust, OIDC,
webhook HMAC and credential checks apply unchanged. It fails safe. Unset or empty means off.
Accepted values are `true/false/1/0/yes/no/on/off` in any case. **Anything else refuses
startup** rather than guessing whether the instance may contact providers.

It is a second line of defense. The first is the network:

- run the drill where it has no route to the providers (no outbound network, or a firewall);
- give it a different hostname;
- **never point provider webhooks or the GitHub App's callback/setup URLs at it.** Isolation does not refuse inbound webhooks: receiving one contacts no provider, but a delivered event is applied to the drill's snapshots, so the drill drifts from the backup it is meant to verify, and production stops receiving the events the provider sends to the drill instead.

## Drill: restore a production backup into an isolated instance

```bash
# 1. Back up production (it keeps running).
scripts/ops/backup.sh --container hangar --out-dir /srv/drill
# 2. Restore into a NEW volume.
scripts/ops/restore.sh --backup /srv/drill/hangar-<UTC>.db --volume hangar-drill --image <the production image>
# 3. Start it isolated, on loopback, with the production key from the secret store.
docker run -d --name hangar-drill -p 127.0.0.1:18000:8000 -v hangar-drill:/data \
  --env-file drill.env <the production image>
```

`drill.env` holds:

- `HANGAR_SECRET_KEY`: the production key;
- `HANGAR_ISOLATE_PROVIDERS=true`;
- `HANGAR_SEED_DEMO_DATA=false`;
- an access mode. Use the production one to rehearse access too. CI uses forward-auth with a proxy secret and one allowed user.

Then verify, and **record the elapsed time of each step**:

| Check | How | Expect |
|---|---|---|
| counts | `hangar_backup.py inspect` on the drill volume vs the backup manifest | equal |
| credential usability | `GET /api/v1/access` → `credentials` | `unreadable: 0` (the key matches) |
| access restrictions | an anonymous request; a request without the proxy secret | 401/403 |
| pending state | the repos with Hangar PRs | `pending` with the PR number |
| audit continuity | `GET /api/v1/providers/audit`; then a demo remediation | the old entries, then exactly one new entry on top |
| isolation | `GET /api/v1/providers/<live id>/repos`; `DELETE /api/v1/providers/<live id>` | 409 and 409 |

Remove the drill afterwards: `docker rm -f hangar-drill && docker volume rm hangar-drill`. The
drill volume holds production credentials; treat it like a backup.

CI runs exactly this (`restore-clean-instance` in the rehearsal) against a seeded fixture.

## Recovery on a replacement host

1. **Freeze writes:** stop the old instance if it is still up (`docker compose stop hangar`). From now on nothing may sync or remediate there.
2. Take the final backup. If the old host is gone, use the newest backup you have; anything written after it is lost.
3. On the new host:
   - install Docker;
   - check out `deploy/` and `scripts/ops/`;
   - recreate `deploy/.env` from your secret store and `deploy/.env.example`;
   - restore the OIDC CA bundle if you use one;
   - configure the reverse proxy.
4. Restore into the new volume. Start **isolated** (`HANGAR_ISOLATE_PROVIDERS=true`) and run the checks in the table above.
5. Cut over:
   - set `HANGAR_ISOLATE_PROVIDERS=false` and restart;
   - point DNS at the new host;
   - update the provider webhook URLs, the GitHub App callback/setup URLs and the IdP redirect URL if the hostname changed.
6. Prove real credentials work: sync one live connection and confirm `last_sync` advances with no authentication `unknown`s.

> **Not yet rehearsed on a real replacement host or with real provider credentials.** CI proves
> the restore, the key handling and isolation with a fixture connection on one runner. The
> owner-run drill is tracked in [#223](https://github.com/get2knowio/hangar/issues/223).
