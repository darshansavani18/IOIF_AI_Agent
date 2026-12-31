"""Lazy PySide6 floating always-on-top HUD + element highlight overlay."""

from __future__ import annotations

from overlay.hud_state import HudSnapshot


def create_pyside_overlay_app() -> object:
    """Create a minimal always-on-top PySide6 HUD window (requires `.[overlay]`)."""
    try:
        from PySide6.QtCore import Qt  # type: ignore[import-not-found]
        from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("PySide6 is not installed. Run: pip install -e '.[overlay]'") from exc

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.setWindowTitle("IOIF-Desktop HUD")
    window.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)

    layout = QVBoxLayout(window)
    status_label = QLabel("IOIF: IDLE")
    detail_label = QLabel("Ready")
    layout.addWidget(status_label)
    layout.addWidget(detail_label)

    def update(snapshot: HudSnapshot) -> None:
        status_label.setText(
            f"IOIF [{snapshot.mode}] • {snapshot.state} • {snapshot.progress_pct:.0f}%"
        )
        detail = snapshot.active_node_title or snapshot.last_transcript or snapshot.goal_summary
        detail_label.setText(detail[:80])

    window.update_snapshot = update  # type: ignore[attr-defined]
    return app, window
