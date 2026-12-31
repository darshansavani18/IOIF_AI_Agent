"""Perception helpers (screen capture hashing and UIA state diffs)."""

from perception.diff import UiTreeDiff, diff_ui_trees, frame_changed, hash_frame_bytes

__all__ = ["UiTreeDiff", "diff_ui_trees", "frame_changed", "hash_frame_bytes"]
