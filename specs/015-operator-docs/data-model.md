# Data model: Accurate operator docs and support boundaries

No persistent data and no product schema change. The entities are document structures.

## Control row (`docs/release/repository-controls.md`)

| Field | Meaning |
|---|---|
| Control | The #62 item or the setting named by this spec |
| Source | `#62` or `spec 015` |
| Observed | value, endpoint, date, and whether anonymous or token-scoped; or **not visible** |
| Disposition | `done` · `owner action` · `not adopted (reason)` · `unverified` |
| Next | the owner action or tracking issue |

## Pending link (`scripts/links_pending.txt`)

`<repo-relative path>  # <owning spec or issue>`. Valid only while the path is absent.

## Ledger claims (append-only, `docs/release/ledger.toml`)

| Claim | Status | Evidence class |
|---|---|---|
| `DOCS-OPERATOR-GUIDE` | unverified | inspection (structure), mocked (link check); second-person run pending |
| `DOCS-LINKS` | unverified | mocked (pytest at branch revision); external run as inspection |
| `SECURITY-REPORTING` | contradicted until private reporting is enabled | inspection (anonymous REST) |
| `SECURITY-ACK` | unverified | none — owner decision |
| `REPO-CONTROLS-62` | unverified | inspection (REST, partly not visible) |

Updated: `README-LICENSE`, `README-GITEA`, `README-ETAG-QUOTA` (new wording + inspection
evidence at the branch revision; statuses no stronger than the evidence).
