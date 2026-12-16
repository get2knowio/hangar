# Contract: `scripts/check_links.py`

```
python scripts/check_links.py [check] [--root PATH] [--external] [--timeout SECONDS]
```

| Exit | Meaning |
|---|---|
| 0 | no broken relative link or anchor (and, with `--external`, no broken absolute link) |
| 1 | at least one broken link; each printed as `path:line: target — reason` |
| 2 | usage error |

Offline (default): relative links and anchors only; absolute `http(s)://` links are counted,
not fetched. `--external` additionally fetches each distinct absolute URL anonymously
(`HEAD`, then `GET` on 405/501), with no `Authorization` header and no environment token, and
prints a summary: `ok`, `broken` (404/410), `unauthenticated-unavailable` (401/403/429, login
walls, network refusal). Only `broken` affects the exit code.

Scope: `*.md` files under the root, excluding `specs/`, `node_modules/`, `.venv/`, `.git/`,
`frontend/dist/`, `docs/prototype/`.

Anchor rule (GitHub): lowercase the heading text with Markdown emphasis/code/link syntax
removed, delete every character that is not a letter, digit, space, `-` or `_`, replace each
space with `-`; the n-th repeat of the same slug gets `-n`. `<a id="x">` / `<a name="x">` also
define `x`.

Pending list: `scripts/links_pending.txt`. A missing target listed there is reported as
`pending (<owner>)` and does not fail; a listed target that exists is checked normally and the
entry is reported as `stale pending entry` (informational).

Python API (for tests): `check(root: Path) -> list[Finding]`, `slugs(markdown: str) -> set[str]`,
`main(argv) -> int`.
