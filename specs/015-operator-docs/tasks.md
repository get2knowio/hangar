# Tasks: Accurate operator docs and support boundaries

**Input**: `specs/015-operator-docs/` (spec, plan, research, data-model, contracts, quickstart)

**Tests**: required by FR-005, FR-010 and constitution VII (every defect fixed lands with a test).

## Phase 1: Setup

- [ ] T001 Record baselines (backend pytest, frontend vitest) on the untouched branch.

## Phase 2: Foundational — the link checker (US5, blocks the doc phases' verification)

- [ ] T002 [US5] Write failing tests `backend/tests/unit/test_doc_links.py`: broken file link,
  broken anchor, valid anchor with punctuation/backticks/em dash, duplicate-heading suffix,
  links in fenced code ignored, directory link, `<a id>` anchor, pending entry accepted while
  absent and checked when present, the committed tree passes, the script never reads a token.
- [ ] T003 [US5] Implement `scripts/check_links.py` per `contracts/link-checker.md` and
  `scripts/links_pending.txt` (`docs/connecting.md` → spec 013, `docs/quickstart.md` → spec 014).
- [ ] T004 [US5] Run the checker on `main`'s tree; fix every pre-existing broken link it finds
  (each becomes a regression covered by the committed-tree test).

## Phase 3: US2 — operator guide separated from development (P1)

- [ ] T005 [US2] Create `docs/configuration.md` from CONTRIBUTING § Configuration (table,
  footnotes, key generation/rotation); fix the `HANGAR_IMAGE` row and pin guidance.
- [ ] T006 [US2] Point `test_every_setting_is_in_the_contributing_table` at
  `docs/configuration.md` (same rule; rename the test accordingly).
- [ ] T007 [US2] Write `docs/operator-guide.md`: install (pinned), support matrix, permissions,
  data stored and sent, authentication, network diagram, webhook reachability, polling limits,
  scoring examples, remediation tiers, backup, upgrade, uninstall, troubleshooting, known
  limitations, getting help, fresh-host walkthrough (second-person check).
- [ ] T008 [US2] Write `docs/known-limitations.md`, each item linked to an issue or ledger claim.
- [ ] T009 [US2] Reduce CONTRIBUTING.md to development setup, tests and spec workflow, with a
  `Configuration` pointer section; move GitHub App/Gitea/access-mode/persistence operator text
  into the operator guide (or link the owning page); fix the stale "23-check" and
  "costs no quota" text in passing.

## Phase 4: US1 — README (P1)

- [ ] T010 [US1] Capture demo-data screenshots of the current SPA (overview, scorecard, repo
  detail) into `docs/images/`; if impossible, file one issue and describe the screens in text.
- [ ] T011 [US1] Rewrite README.md: fit, status and versions, screenshots, install a pinned
  image, how it works (quota wording), catalog (unchanged tables), `.hangar.json`, providers
  (ledger classifications), security posture, documentation, getting help, license (AGPLv3 +
  source link).
- [ ] T012 [US1] Classify new README sections in `test_release_ledger.py`
  (`README_PROMISE_SECTIONS` / `README_NO_PROMISE_SECTIONS`) and make sure a claim cites each
  promise section.

## Phase 5: US3 — reporting (P2)

- [ ] T013 [US3] Rewrite SECURITY.md (observed private-reporting state, content-free fallback,
  supported-version policy, seven-day target with open owner, scope, redaction).
- [ ] T014 [US3] Issue forms: bug form (version/digest, access mode, provider, deployment,
  redaction guidance, secret-free access export), chooser (`config.yml`: security → SECURITY.md,
  drop the dead discussions link, add docs link), new `security_contact.yml` content-free form,
  feature form unchanged except link to the docs; PR template gates match reality (no Makefile).

## Phase 6: US4 — #62 controls review (P2)

- [ ] T015 [US4] Observe each #62 control and the spec's settings via `gh api`/anonymous `curl`;
  write `docs/release/repository-controls.md` per `contracts/controls-review.md`.
- [ ] T016 [US4] Run `scripts/check_links.py --external` and the documented read-only commands
  without credentials; record results (and what could not be checked here) in the review.

## Phase 7: Ledger, changelog, owner evidence

- [ ] T017 File ONE owner-evidence issue: second-person fresh-host run; enable private
  vulnerability reporting; name the seven-day responder (open owner decision); the other
  #62 owner actions. Record its number.
- [ ] T018 Ledger: append `DOCS-OPERATOR-GUIDE`, `DOCS-LINKS`, `SECURITY-REPORTING`,
  `SECURITY-ACK`, `REPO-CONTROLS-62`; update README-LICENSE, README-GITEA, README-ETAG-QUOTA
  (claim text to the new wording, inspection evidence at the branch revision); render + check.
- [ ] T019 CHANGELOG `[Unreleased]`: docs entry and a pointer to known limitations; CLAUDE.md
  SPECKIT pointer to this plan and the operator-doc pointer line.

## Phase 8: Polish & gates

- [ ] T022 [US2] Extend `test_readme_and_docstring_check_counts_match_the_registry` to
  CONTRIBUTING.md, `docs/operator-guide.md` and `docs/configuration.md` (FR-015; CONTRIBUTING
  said "23-check").
- [ ] T020 Adversarial review of every new statement against code/ledger (honest state);
  every defect found gets a test where testable.
- [ ] T021 Gates: backend `ruff check . && mypy && pytest`, `ruff check ../scripts`,
  `ruff format --check` on new files; frontend `npm run lint && npm run build && npm test`;
  `release_ledger.py check` (+ `--view`), `check_inventory.py check`, `check_links.py`.

## Dependencies

T002→T003→T004 before T021. T005→T006. T007/T008 after T005. T011 after T010 and T007.
T012 after T011. T017 before T018 (claims cite the issue). T015→T016.

## Deferred Work

None planned; any item that cannot be completed here becomes a tracked issue.
