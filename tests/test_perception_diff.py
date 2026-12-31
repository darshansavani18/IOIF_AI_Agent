"""Unit tests for UIA tree diffs and frame hashing."""

from __future__ import annotations

from actions.uia import UiControl
from perception.diff import diff_ui_trees, frame_changed


def test_ui_tree_diff_detects_added_removed_changed() -> None:
    prev = [
        UiControl(control_id="1", name="OK", control_type="Button", value=""),
        UiControl(control_id="2", name="Cancel", control_type="Button", value=""),
    ]
    curr = [
        UiControl(control_id="1", name="OK", control_type="Button", value="pressed"),
        UiControl(control_id="3", name="Retry", control_type="Button", value=""),
    ]
    diff = diff_ui_trees(prev, curr)
    assert diff.is_empty is False
    assert [c.control_id for c in diff.added] == ["3"]
    assert diff.removed == ("2",)
    assert [c.control_id for c in diff.changed] == ["1"]

    same = diff_ui_trees(curr, curr)
    assert same.is_empty is True


def test_frame_changed_hash() -> None:
    changed1, h1 = frame_changed(None, b"frame-A")
    changed2, h2 = frame_changed(h1, b"frame-A")
    changed3, h3 = frame_changed(h2, b"frame-B")
    assert changed1 is True
    assert changed2 is False and h1 == h2
    assert changed3 is True and h3 != h2
