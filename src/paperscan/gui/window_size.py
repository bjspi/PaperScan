"""Initial window sizes that fit small or scaled screens."""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QWidget

#: Room left for the window frame and title bar.
FRAME_ALLOWANCE = QSize(20, 48)


def resize_within_screen(window: QWidget, size: QSize) -> None:
    """Resize ``window`` to ``size``, or less if the screen is smaller (its buttons must stay reachable)."""
    window.resize(size.boundedTo(window.screen().availableSize() - FRAME_ALLOWANCE))
