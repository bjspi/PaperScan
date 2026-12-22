"""Actions for the page shown in the editor: a centred icon bar above the photo.

The same actions are available as keyboard shortcuts and in the page strip's
right-click menu; all of them are created here so they exist only once.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QFrame, QHBoxLayout, QToolButton, QWidget

from paperscan.gui.line_icons import LineIcon, line_icon
from paperscan.session import CROP_STEP

ICON_SIZE = 18
REMOVE_COLOR = "#c2410c"


class PageAction(StrEnum):
    """Something done to the current page."""

    ROTATE_LEFT = "rotate_left"
    ROTATE_RIGHT = "rotate_right"
    DETECT_EDGES = "detect_edges"
    WHOLE_PHOTO = "whole_photo"
    SHRINK = "shrink"
    EXPAND = "expand"
    REMOVE = "remove"


@dataclass(frozen=True)
class _ActionSpec:
    """Icon, label, shortcut and colour of a page action."""

    icon: LineIcon | None
    label: str
    shortcut: str = ""
    text: str = ""
    #: Icon colour; empty follows the theme.
    color: str = ""


ACTIONS: dict[PageAction, _ActionSpec] = {
    PageAction.ROTATE_LEFT: _ActionSpec(LineIcon.ROTATE_LEFT, "Rotate left", "Ctrl+L"),
    PageAction.ROTATE_RIGHT: _ActionSpec(LineIcon.ROTATE_RIGHT, "Rotate right", "Ctrl+R"),
    PageAction.DETECT_EDGES: _ActionSpec(LineIcon.DETECT_EDGES, "Detect edges again", "Ctrl+D"),
    PageAction.WHOLE_PHOTO: _ActionSpec(LineIcon.WHOLE_PHOTO, "Use the whole photo", "Ctrl+Shift+D"),
    PageAction.SHRINK: _ActionSpec(None, f"Move edges inward by {CROP_STEP:.2%} per side", text=f"−{CROP_STEP:.2%}"),
    PageAction.EXPAND: _ActionSpec(None, "Move edges outward by one step", text=f"+{CROP_STEP:.2%}"),
    PageAction.REMOVE: _ActionSpec(LineIcon.TRASH, "Remove page from the document", "Del", color=REMOVE_COLOR),
}
#: Actions separated from the others in the bar.
_GROUP_STARTS = {PageAction.DETECT_EDGES, PageAction.SHRINK, PageAction.REMOVE}


class PageToolbar(QFrame):
    """Centred icon buttons for the current page plus matching window shortcuts."""

    action_requested = Signal(object)  # PageAction

    def __init__(self, icon_color: str, parent: QWidget | None = None) -> None:
        """Create the buttons (icons in ``icon_color``) and the shortcut actions."""
        super().__init__(parent)
        self.setObjectName("pageToolbar")
        self.actions_for_window: list[QAction] = []
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(4)
        layout.addStretch(1)
        for action, spec in ACTIONS.items():
            if action in _GROUP_STARTS:
                layout.addSpacing(6)
            command = QAction(spec.label, self)
            if spec.icon is not None:
                command.setIcon(line_icon(spec.icon, spec.color or icon_color, ICON_SIZE))
            if spec.text:
                command.setIconText(spec.text)
                command.setToolTip(spec.label)
            if spec.shortcut:
                command.setShortcut(QKeySequence(spec.shortcut))
                command.setToolTip(f"{spec.label} ({spec.shortcut})")
            command.triggered.connect(lambda _checked=False, action=action: self.action_requested.emit(action))
            self.actions_for_window.append(command)
            button = QToolButton()
            button.setObjectName("pageAction")
            button.setDefaultAction(command)
            button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addWidget(button)
        layout.addStretch(1)
        self.set_page_actions_enabled(False)

    def set_page_actions_enabled(self, enabled: bool) -> None:
        """Enable buttons and shortcuts when a page is shown."""
        for action in self.actions_for_window:
            action.setEnabled(enabled)
