"""The tree index never reports a path absent unless the tree could answer for it (#226)."""

from __future__ import annotations

from hangar.providers.tree import TreeIndex, build_tree_index

_ITEMS = [
    {"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40},
    {"path": "dist/app.exe", "mode": "100644", "type": "blob", "sha": "2" * 40},
    {"path": ".github/workflows/ci.yml", "mode": "100644", "type": "blob", "sha": "3" * 40},
    {"path": ".github/workflows/link.yml", "mode": "120000", "type": "blob", "sha": "4" * 40},
]


def _index(*, truncated: bool = False) -> TreeIndex:
    return build_tree_index(
        _ITEMS,
        truncated=truncated,
        paths=frozenset({"README.md", "LICENSE"}),
        workflow_dirs=(".github/workflows",),
        binary_extensions=(".exe",),
    )


def test_a_complete_tree_answers_only_for_the_paths_it_indexed() -> None:
    index = _index()
    assert index.lookup("README.md") is True
    assert index.lookup("LICENSE") is False
    # Not indexed: unknown, so the caller probes it rather than calling it absent.
    assert index.lookup("SECURITY.md") is None


def test_a_truncated_tree_never_reports_absence() -> None:
    index = _index(truncated=True)
    assert index.lookup("README.md") is True
    assert index.lookup("LICENSE") is None


def test_workflows_skip_symlinks_and_binaries_are_seen() -> None:
    index = _index()
    assert [p for p, _ in index.workflows] == [".github/workflows/ci.yml"]
    assert index.has_binaries


def test_an_empty_repository_has_no_files() -> None:
    assert TreeIndex().lookup("README.md") is False
