# Tester feedback (template)

One copy per tester, per path. Keep the filled copy private unless the tester agrees to share it
(`private: <where>` in the decision record's `[[tester]]` entry). Record facts, not secrets: no
tokens, keys, passwords, private repository names or internal hostnames.

- **Tester**: a handle or "tester A"; first-time self-hoster or upgrading operator
- **Candidate**: version and image digest from the frozen inputs (`frozen-inputs.json`)
- **Docs revision**: the frozen `docs` tree id, or the release tag
- **Host**: OS and architecture, Docker and Compose versions (no hostnames)
- **Path**: which steps were followed (quickstart, demo, real instance, access mode, provider,
  read-only or writable connection, a reviewed fix PR, backup, restore, upgrade)

## Timings

| Segment | Start | End | Minutes | External delay? (pull, provider setup, provider API) |
|---|---|---|---|---|
| Empty directory to the demo | | | | |
| Demo to a running real instance | | | | |
| Real instance to a first sync | | | | |
| First sync to a failing check and its fix | | | | |

## What happened

- Where the docs were unclear or wrong (quote the sentence and the file):
- Where Hangar showed something that was not true:
- Errors seen (copy the message, redact secrets):
- Anything that wrote to a repository unexpectedly:

## Verdict

- **Blocking?** yes / no. A blocking problem stops every approval (decision record rule D013)
  until it is fixed and the affected steps are re-run on the final digest.
- Would you run this yourself? Why or why not?
