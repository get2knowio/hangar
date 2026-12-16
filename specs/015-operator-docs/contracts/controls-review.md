# Contract: the #62 controls review

File: `docs/release/repository-controls.md`. One table; one row per control:

| Control | Source | Observed (date, how) | Disposition | Next |

Dispositions: `done` (observed in the desired state), `owner action` (observed not in the
desired state; needs repository/org admin), `unverified` (not visible to this reviewer),
`not adopted` (a recorded decision with its reason; only the owner can make one — this spec
records none on the owner's behalf).

Every row names the REST endpoint (or UI path) used, and whether it was read anonymously. A
setting that needs admin scope is never inferred from a side effect.
