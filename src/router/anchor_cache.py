"""Dual-speed UIA control anchor cache to bypass full-tree scans & VLM re-grounding."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from actions.uia import UiControl


@dataclass(slots=True)
class UiAnchor:
    window_title: str
    logical_name: str
    control_id: str
    name: str
    control_type: str
    bounds: tuple[int, int, int, int]
    updated_at_epoch: float
    hit_count: int = 0
    miss_count: int = 0


class AnchorCache:
    """In-memory + JSON-persistable cache mapping (window, logical_name) -> UiAnchor."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], UiAnchor] = {}
        self._hits = 0
        self._misses = 0

    @staticmethod
    def _key(window_title: str, logical_name: str) -> tuple[str, str]:
        return (window_title.strip().lower(), logical_name.strip().lower())

    @property
    def hit_rate(self) -> float:
        total = self._hits + self._misses
        return round((self._hits / total) * 100.0, 2) if total else 0.0

    def __len__(self) -> int:
        return len(self._entries)

    def put(self, window_title: str, logical_name: str, control: UiControl) -> UiAnchor:
        anchor = UiAnchor(
            window_title=window_title,
            logical_name=logical_name,
            control_id=control.control_id,
            name=control.name,
            control_type=control.control_type,
            bounds=control.bounds,
            updated_at_epoch=time.time(),
        )
        self._entries[self._key(window_title, logical_name)] = anchor
        return anchor

    def get(self, window_title: str, logical_name: str) -> UiAnchor | None:
        anchor = self._entries.get(self._key(window_title, logical_name))
        if anchor is None:
            self._misses += 1
            return None
        anchor.hit_count += 1
        self._hits += 1
        return anchor

    def record_miss(self, window_title: str, logical_name: str) -> None:
        anchor = self._entries.get(self._key(window_title, logical_name))
        if anchor is not None:
            anchor.miss_count += 1
        self._misses += 1

    def invalidate(self, window_title: str, logical_name: str | None = None) -> int:
        win_norm = window_title.strip().lower()
        if logical_name is not None:
            removed = self._entries.pop(self._key(window_title, logical_name), None)
            return 1 if removed is not None else 0
        keys = [k for k in self._entries if k[0] == win_norm]
        for k in keys:
            del self._entries[k]
        return len(keys)

    def save_json(self, path: Path | str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(a) for a in self._entries.values()]
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def load_json(self, path: Path | str) -> int:
        target = Path(path)
        if not target.exists():
            return 0
        items = json.loads(target.read_text(encoding="utf-8"))
        loaded = 0
        for item in items:
            bounds = tuple(int(v) for v in item["bounds"])
            if len(bounds) != 4:
                continue
            anchor = UiAnchor(
                window_title=str(item["window_title"]),
                logical_name=str(item["logical_name"]),
                control_id=str(item["control_id"]),
                name=str(item["name"]),
                control_type=str(item["control_type"]),
                bounds=(bounds[0], bounds[1], bounds[2], bounds[3]),
                updated_at_epoch=float(item["updated_at_epoch"]),
                hit_count=int(item.get("hit_count", 0)),
                miss_count=int(item.get("miss_count", 0)),
            )
            self._entries[self._key(anchor.window_title, anchor.logical_name)] = anchor
            loaded += 1
        return loaded
