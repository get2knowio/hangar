# Data Model: Beta Release Qualification Ledger

The model is serialized as TOML in `docs/release/ledger.toml`. `contracts/ledger-schema.md` gives the exact field list and the check rules. This document describes the entities, their relationships, and how status changes.

## Entities

### Release Candidate (`[candidate]`, `[[candidate_history]]`)
The artifact a qualification applies to: a release tag and its commit, the selected main commit, the commit distance between them, the revision being qualified, and (once promoted) the image digest. It also carries one **Tag Observation** per registry tag compared: tag, digest, platforms, and whether it matches the release.
- Exactly one current candidate. Earlier ones move to history; nothing is deleted (FR-003).
- Tag observations record what the registry actually served. A mismatch is data, never corrected (FR-002).

### Claim (`[[claim]]`)
One public promise or success criterion. It has an id, title, text, source, an optional `sc` trace list, a journey, owner, role, implementation pointers, existing tests, missing proof, status, revision/digest, follow-ups and evidence items.
- **Relationships**: has 0..n **Existing Tests** and 0..n **Evidence Items**. It is referenced by 0..n **Matrix Rows**, **Decision gating** entries and **Pending Changes**.

### Existing Test (`claim.tests[]`)
A pointer to a test that exists today: path, test names, and class (`mocked`, `packaged` or `real-provider`). This describes coverage only and is not evidence that the claim holds.

### Evidence Item (`[[claim.evidence]]`)
A dated observation. It records its class (`mocked`, `packaged`, `real-provider` or `inspection`), the environment, the steps, the expected and observed results, the revision, the digest (for packaged and real-provider classes), and an optional sanitized artifact pointer.

### Support-Matrix Row (`[[matrix]]`)
One provider path (`github-app`, `github-pat`, `ghes`, `ghec-dr` or `gitea`) combined with one tested combination: provider version, permission, access mode, database and arch. Each row carries a classification, the claim ids that evidence it, and what a user loses on that row.

### Scope Decision (`[[decision]]`)
A dated, owned record of what the beta includes and excludes, which claims gate the announcement, the rule for using those gates, and how the decision was ratified. Exactly one decision is `adopted`, and it is the first listed. Older decisions are `superseded`, never deleted.

### Pending Change (`[[pending]]`)
An open PR or backlog item, recorded in its observed state. It lists the claim ids it would affect and the rule for re-qualifying them if it merges.

## Claim status: state transitions

```
                 ┌──────────── new evidence contradicts README/spec text ───────────┐
                 ▼                                                                   │
  (new) ──► unverified ──── evidence meets expectation at candidate revision ──► verified
                 │                                                                   │
                 └── evidence run, result ≠ expected ──► failed ◄── re-run on new ───┘
                                                           │        digest fails
                                                           └── fix lands + re-run passes ──► verified

  verified ──(candidate revision/digest changes and the claim's evidence is packaged/real-provider)──► unverified
  contradicted ──(the contradicted text or artifact is corrected, and evidence is re-run)──► verified | unverified
```

Rules:
- Every claim starts `unverified` unless this spec records evidence that supports another status (FR-014).
- `verified` requires evidence at the **current candidate revision**. Packaged and real-provider evidence is bound to a digest, so it does not carry over to a new digest (FR-017).
- `contradicted` is for a promise that current artifacts disagree with. Both the promise and the observation are recorded (FR-008).
- `failed` is for a test or run whose observed result differed from the expected one.
- Only `verified` claims may omit a follow-up (FR-022).

## Matrix classification rules
- `supported` needs at least one referenced claim that is `verified` and has `packaged` or `real-provider` evidence for that exact combination (FR-011, L011).
- `experimental` means the path is implemented but has no such evidence yet. `deferred` means it is not offered in the beta.
- Both `experimental` and `deferred` rows must say what a user loses (FR-012, L012).

## Decision rules
- `gating` claim ids must exist (L010). The `rule` text must say that announcement is blocked while any gating claim is not verified (FR-020, L013).
- Scope may be reduced only by adding a new decision with a later date, which sets the previous one to `superseded`. Editing gating entries in place is not a way to reduce scope (FR-020).
