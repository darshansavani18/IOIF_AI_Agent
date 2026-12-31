"""Lightweight UI tree and frame diff utilities for the dual-speed router."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from actions.uia import UiControl


@dataclass(frozen=True, slots=True)
class UiTreeDiff:
    added: tuple[UiControl, ...]
    removed: tuple[str, ...]
    changed: tuple[UiControl, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


def diff_ui_trees(
    previous: Sequence[UiControl],
    current: Sequence[UiControl],
) -> UiTreeDiff:
    """Compute minimal added/removed/changed control deltas to reduce planner tokens."""
    prev_map = {c.control_id: c for c in previous}
    curr_map = {c.control_id: c for c in current}

    added = tuple(c for cid, c in curr_map.items() if cid not in prev_map)
    removed = tuple(cid for cid in prev_map if cid not in curr_map)
    changed = tuple(c for cid, c in curr_map.items() if cid in prev_map and c != prev_map[cid])
    return UiTreeDiff(added=added, removed=removed, changed=changed)


def hash_frame_bytes(frame: bytes) -> str:
    """Return SHA-256 hex digest of a captured frame buffer for fast change detection."""
    return hashlib.sha256(frame).hexdigest()


def frame_changed(prev_hash: str | None, new_frame: bytes) -> tuple[bool, str]:
    """Compare raw frame bytes against previous SHA-256 hash."""
    digest = hash_frame_bytes(new_frame)
    return (prev_hash != digest, digest)
