<!--
PR titles must follow Conventional Commits (enforced by the PR title workflow),
e.g. `feat(providers): add Gitea ruleset detection` — the title becomes the
squash-commit subject on main.
-->

## What & why

<!-- What does this change and what problem does it solve? Link any issue: Closes #123 -->

## How was it verified?

- [ ] Backend gates pass locally (from `backend/`): `ruff check . && mypy && pytest`, plus `ruff check ../scripts`
- [ ] Frontend gates pass locally (from `frontend/`): `npm run lint && npm run build && npm test` (and `npm run gen:api` if the OpenAPI contract changed)
- [ ] New/changed behaviour is covered by tests; every defect fixed lands with a regression test
- [ ] Docs updated if user-facing (README, `docs/operator-guide.md`, `docs/configuration.md`, CHANGELOG `[Unreleased]`); `python scripts/check_links.py` passes
- [ ] Release ledger updated if a README promise or its evidence changed (`python scripts/release_ledger.py check`)

## Notes for the reviewer

<!-- Anything worth calling out: trade-offs, follow-ups, screenshots. -->
