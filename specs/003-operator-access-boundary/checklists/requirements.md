# Specification Quality Checklist: Operator Access Boundary

- [x] No unresolved [NEEDS CLARIFICATION] markers (12 questions auto-accepted, see spec Clarifications)
- [x] Every FR is testable and mapped to a task (analyze pass 2026-12-15: FR-001..FR-025 → T005..T029, no orphans)
- [x] Success criteria are measurable
- [x] Packaged/real-IdP evidence is explicitly out of reach here and recorded as a ledger gap, not claimed
- [x] Cross-spec touches named (deploy/Dockerfile CMD/ENV only)

## Analyze findings (auto-remediated)

| ID | Finding | Remediation |
|---|---|---|
| A1 | FR-015 names App-registration secrets but no task covered the GitHub App flow's storage path | T012's global 409 handler covers `app_flow` `encrypt`; T013 asserts it |
| A2 | FR-019 "MUST NOT accept a credential" had no explicit test | T016/T018 assert 400 for `PUT …/credential` on a demo connection |
| A3 | Spec edge case "rotation finds unreadable ciphertext" not in any task | Added to T018 |
