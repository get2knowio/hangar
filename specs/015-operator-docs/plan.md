# Implementation Plan: Accurate operator docs and support boundaries

**Branch**: `015-operator-docs` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/015-operator-docs/spec.md`

## Summary

Rewrite the README so a stranger can decide fit, see the current product, install a pinned
image and find help; move every operator fact out of CONTRIBUTING.md into one operator guide
(`docs/operator-guide.md`) plus a configuration reference (`docs/configuration.md`); add a
known-limitations page; correct SECURITY.md and the issue forms against the repository's real
settings; record the #62 controls review with per-control evidence; and add a
standard-library link checker that runs offline in CI and unauthenticated on demand. No product
code changes. The two human-only items — a second person's fresh-host run and the owner of the
seven-day acknowledgment — are written as procedures, filed as one owner-evidence issue and
left unverified in the ledger.

## Technical Context

**Language/Version**: Markdown, YAML issue forms; Python 3.12+ standard library for
`scripts/check_links.py` (same style as `scripts/check_inventory.py` and
`scripts/release_ledger.py`).

**Primary Dependencies**: none new. Tests use pytest in the backend suite (the existing pattern
for repository scripts, e.g. `backend/tests/unit/test_check_inventory.py`).

**Storage**: N/A. **Testing**: `pytest` (backend suite, serial, hermetic); `ruff check
../scripts`. **Target Platform**: GitHub rendering of Markdown (anchor rules).

**Project Type**: documentation + repository tooling. **Constraints**: no network in CI; no
token in the external mode; no product code; sibling-lane files (`deploy/`, `docs/connecting.md`,
`docs/quickstart.md`, the Providers screen) are linked, never edited.

**Scale/Scope**: ~10 Markdown files, 3 issue forms, 1 script, 2 test modules, ledger edits.

### Grounding against current `main` (1e1858d)

The prompt cites no file/line anchors. The ledger evidence this spec revisits was re-checked:

| Ledger evidence (rev 5ebdb64) | On `main` today |
|---|---|
| README-LICENSE: "See repository for license details." | still true (README last line); LICENSE is AGPL-3.0 (GitHub reports `AGPL-3.0`) |
| README-GITEA: intro "designed-for", § Providers "first-class" | still both (README lines 4-5 and § Providers); CONTRIBUTING § Gitea setup says "first-class" and "23-check catalog" (wrong count) |
| README-ETAG-QUOTA: "A poll that finds nothing changed costs no API quota" | still in README § How it works and CONTRIBUTING § GitHub App setup; `docs/sync-cost.md` measures 2 non-304 requests per unchanged repo (mocked) and #225 is open |
| README-CATALOG-COUNT: 32 | README says 32 everywhere; CONTRIBUTING § Gitea says 23 (stale) |
| Image tags: CONTRIBUTING "Pin … `hangar:0.1.0`" | 0.1.0 is the 2026-06-28 initial release; newest is 0.3.11; `latest`/`0`/`0.3` do not match 0.3.11 (ledger `REL-TAGS`, failed) |
| SC-006: `deploy/docker-compose.example.yml:19` points to "the table in README.md" | now line 19-20 points to "the configuration table in CONTRIBUTING.md" (spec 014's file); CONTRIBUTING keeps a `Configuration` section that points onward, so the comment stays true without touching `deploy/` |
| Issue chooser: discussions link | `has_discussions` is **false** (REST, 2026-12-16): the link is dead |
| SECURITY.md / bug form: private vulnerability reporting | `GET /repos/get2knowio/hangar/private-vulnerability-reporting` → `{"enabled": false}` anonymously (2026-12-16) |

Tests that read the files this spec rewrites (must stay green, strictness unchanged):

- `backend/tests/unit/test_check_inventory.py` — README counts and one catalog row per check.
- `backend/tests/unit/test_catalog_doc_urls.py` — every catalog `doc_url` appears in README.
- `backend/tests/unit/test_release_ledger.py` — every README `##` section is classified and
  cited by a claim (`README_PROMISE_SECTIONS`); new sections are added to that map with claims.
- `backend/tests/unit/test_settings_trace.py::test_every_setting_is_in_the_contributing_table`
  — moves to `docs/configuration.md` with the same rule.

## Constitution Check

| Principle | Effect | Status |
|---|---|---|
| I Provider-agnostic | Docs only; no core change. Docs describe providers by ledger classification. | PASS |
| II PR-first | Remediation tiers documented as-is; no behavior change. | PASS |
| III Fail closed | Docs must not weaken a gate: no undocumented variable is introduced; the configuration reference stays complete (test). Security reporting fallback collects no details. | PASS |
| IV Checks are data | README catalog stays tied to the registry by tests. | PASS |
| V Homelab simplicity / second person from docs | This spec's purpose; the second-person run is owner evidence, not claimed. | PASS (evidence pending) |
| VI Observability | Troubleshooting links the structured failure signals. | PASS |
| VII Tests | Link checker and moved configuration test are tested; every defect found lands with a test. | PASS |
| VIII Honest state | Every support statement repeats the ledger; disabled private reporting is stated; nothing unverified is called verified. | PASS |

## Project Structure

### Documentation (this feature)

```text
specs/015-operator-docs/
├── spec.md  plan.md  research.md  data-model.md  quickstart.md  tasks.md
├── checklists/requirements.md
└── contracts/
    ├── link-checker.md        # CLI, exit codes, anchor rules, pending list
    └── controls-review.md     # row format and dispositions for the #62 review
```

### Source (repository root)

```text
README.md                         # rewritten (US1)
CONTRIBUTING.md                   # development only (US2)
SECURITY.md                       # observed reporting state, version policy, ack target (US3)
CHANGELOG.md                      # [Unreleased] docs entry + known limitations (FR-011)
CLAUDE.md                         # SPECKIT pointer; operator-doc pointer line
docs/operator-guide.md            # NEW operator entry point (US2)
docs/configuration.md             # NEW configuration reference moved from CONTRIBUTING (US2)
docs/known-limitations.md         # NEW current limitations, each linked (FR-011)
docs/release/repository-controls.md  # NEW #62 controls review (US4)
docs/release/ledger.toml, LEDGER.md  # claims (FR-013)
docs/images/*.png                 # demo-data screenshots of the current SPA (US1)
.github/ISSUE_TEMPLATE/*.yml      # bug form redaction; chooser links; contact-request form (US3)
.github/PULL_REQUEST_TEMPLATE.md  # real gates (no Makefile)
scripts/check_links.py            # NEW link checker (US5)
scripts/links_pending.txt         # NEW pending sibling-doc paths
backend/tests/unit/test_doc_links.py         # NEW
backend/tests/unit/test_settings_trace.py    # table location follows the move
backend/tests/unit/test_release_ledger.py    # README section classification for new sections
```

**Structure Decision**: one operator entry point that links the existing focused pages, so no
fact is stated in two places that can drift.

## Complexity Tracking

None.
