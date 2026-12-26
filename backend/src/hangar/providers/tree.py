"""One default-branch tree read answers every file-presence question (issue #226).

Both adapters used to probe the contents API once per candidate path — about 45 requests per
repository, most of them 404s. Instead an adapter reads the recursive git tree of the commit it
evaluates once and builds a :class:`TreeIndex` from it: the entries detection looks up, the
workflow files, and whether a committed binary is present.

Honest state (Constitution VIII): a provider caps a recursive tree and marks it ``truncated``.
A path found in a truncated tree is genuinely present, but a path NOT found in one may simply
be past the cut, so :meth:`TreeIndex.lookup` answers ``None`` ("not known") and the adapter
falls back to reading that path directly. A truncated tree never yields a fabricated absence.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# A git object id: SHA-1 (40 hex) or SHA-256 (64 hex).
_OBJECT_ID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")

SYMLINK_MODE = "120000"


def object_id(value: object) -> str | None:
    """``value`` as a lower-case git object id, or None when it is not one."""
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    return low if _OBJECT_ID_RE.match(low) else None


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One tree entry detection may read: its type (``blob``/``tree``/``commit``), file mode
    and object id."""

    type: str
    mode: str
    sha: str

    @property
    def is_regular_file(self) -> bool:
        """A blob that is not a symlink — the only kind whose content is the blob itself."""
        return self.type == "blob" and self.mode != SYMLINK_MODE


@dataclass(slots=True)
class TreeIndex:
    """What detection needs from one commit's tree, and nothing else (kept in memory)."""

    entries: dict[str, TreeEntry] = field(default_factory=dict)
    # (path, entry) of every regular ``*.yml``/``*.yaml`` file directly inside a workflow dir.
    workflows: list[tuple[str, TreeEntry]] = field(default_factory=list)
    has_binaries: bool = False
    truncated: bool = False
    # The paths ``entries`` was built for; None = every path (an empty repository's tree).
    tracked: frozenset[str] | None = None

    def lookup(self, path: str) -> bool | None:
        """True = present, False = absent, None = not known: the tree was truncated, or the
        index was not built to answer for ``path`` (so it is never reported absent)."""
        if path in self.entries:
            return True
        if self.truncated or (self.tracked is not None and path not in self.tracked):
            return None
        return False


def build_tree_index(
    items: Iterable[Any],
    *,
    truncated: bool,
    paths: frozenset[str],
    workflow_dirs: tuple[str, ...],
    binary_extensions: tuple[str, ...],
) -> TreeIndex:
    """Index the entries of a recursive tree listing (GitHub and Gitea share its shape:
    ``path``, ``mode``, ``type``, ``sha``)."""
    index = TreeIndex(truncated=truncated, tracked=paths)
    for item in items:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        kind = item.get("type")
        if not isinstance(path, str) or not isinstance(kind, str):
            continue
        entry = TreeEntry(
            type=kind, mode=str(item.get("mode") or ""), sha=str(item.get("sha") or "")
        )
        if path in paths:
            index.entries[path] = entry
        parent, _, name = path.rpartition("/")
        if parent in workflow_dirs and entry.is_regular_file and name.endswith((".yml", ".yaml")):
            index.workflows.append((path, entry))
        if kind == "blob" and path.lower().endswith(binary_extensions):
            index.has_binaries = True
    return index


class BoundedCache[K, V]:
    """A small LRU map: the content-addressed caches must not grow without bound."""

    def __init__(self, max_entries: int) -> None:
        self._max = max_entries
        self._data: OrderedDict[K, V] = OrderedDict()

    def get(self, key: K) -> V | None:
        value = self._data.get(key)
        if value is not None:
            self._data.move_to_end(key)
        return value

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def put(self, key: K, value: V) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self._max:
            self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)

    def clear(self) -> None:
        self._data.clear()
