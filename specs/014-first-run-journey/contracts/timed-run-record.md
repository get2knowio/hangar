# Owner procedure: timed first-time run and timed real onboarding

Owner evidence (SC-006). Not automatable: it measures a person, and the second part needs a real
provider account. Record results in `docs/release/ledger.toml` claims `FIRST-RUN-TEN-MINUTES`
and `FIRST-RUN-REAL-ONBOARDING` as evidence items with the image digest: part A as class
`packaged` (the published image, run by a person), part B as class `real-provider`; the
`environment` field names the tester and host, `observed` holds the times and the notes.

## A. First-time tester, demo (≤ 10 minutes)

Preconditions: a tester who has never used Hangar; a host with Docker Engine + Compose ≥ 2.24,
`curl`, `openssl`; the image for the release under test NOT yet pulled (record if it was).

1. Give the tester only the published guide URL at the release tag
   (`https://github.com/get2knowio/hangar/blob/v<VERSION>/docs/quickstart.md`). No other help.
2. Start a stopwatch when they open the guide. They work from an empty directory.
3. Stop when the demo overview shows the fixture fleet AND they have opened what the first-run
   guide's "Review a failing check" step points to AND seen an action labelled simulated (for
   example the fix preview on a demo repository).
4. Record every question asked, every deviation from the guide, and every point of hesitation
   longer than 30 s, verbatim.

## B. Real onboarding (timed, external delays separate)

1. Same host and guide; this time the real instance (not the demo) with a real provider account.
2. Time each segment separately:

| Segment | Start | End | Minutes | External delay? |
|---|---|---|---|---|
| Docker/Compose install (if needed) | | | | yes |
| Image pull | | | | yes (network) |
| `.env` + start + health | | | | no |
| Provider token / App creation | | | | yes (provider UI) |
| Read-only connection added | | | | no |
| First sync completed | | | | partly (provider API) |
| Failing check opened + safest action identified | | | | no |

3. Note the provider, account type, number of repos and the first sync's recorded duration.

## C. Close the loop

Every undocumented step found becomes a correction to `docs/quickstart.md` (and, if it is a
product defect, an issue), then the affected segment is re-run and re-timed. Record both runs.

## Recording template

```text
Release / image digest:
Host OS, Docker, Compose versions:
Tester (first-time? Y/N):
A. demo time (mm:ss):          questions/deviations:
B. segments (table above):     provider/account:
Undocumented steps found:      corrections (PR/commit):     retest time:
```
