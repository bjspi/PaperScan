"""Inputs that leave the mouse wheel to the page they sit on.

A dropdown or slider inside a scrolling panel would otherwise change its value
whenever the pointer happens to be over it while the user scrolls.
"""

from __future__ import annotations

from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QComboBox, QSlider


class ScrollSafeComboBox(QComboBox):
    """A dropdown that never changes with the mouse wheel."""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt API
        """Let the surrounding panel scroll."""
        event.ignore()


class ScrollSafeSlider(QSlider):
    """A slider that never changes with the mouse wheel."""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt API
        """Let the surrounding panel scroll."""
        event.ignore()
