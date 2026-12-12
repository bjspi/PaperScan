"""The final step in the side panel: what the export will do, and the Create PDF button."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QGroupBox, QLabel, QProgressBar, QPushButton, QStackedLayout, QVBoxLayout, QWidget

from paperscan.gui.theme import set_style_state

CREATE_MARK = "✓"
CREATE_TEXT = f"{CREATE_MARK}  Create PDF"
#: Style property that colours a capability line (see theme).
CAPABILITY_STATE = "capability"


@dataclass(frozen=True)
class Capability:
    """Whether an export step will run, with a short explanation."""

    ready: bool
    text: str


class WorkflowPanel(QGroupBox):
    """Shows page count, OCR and AI status, and starts the export."""

    create_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the status lines and the button."""
        super().__init__("WORKFLOW", parent)
        self._pages = QLabel()
        self._pages.setObjectName("hint")
        self._status = QLabel()
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setObjectName("hint")
        self._status.hide()
        self._ocr = QLabel()
        self._ai = QLabel()
        for label in (self._ocr, self._ai):
            label.setWordWrap(True)
        status = QGridLayout()
        status.setHorizontalSpacing(10)
        status.addWidget(QLabel("OCR"), 0, 0)
        status.addWidget(self._ocr, 0, 1)
        status.addWidget(QLabel("AI"), 1, 0)
        status.addWidget(self._ai, 1, 1)
        status.setColumnStretch(1, 1)
        self._create = QPushButton(CREATE_TEXT)
        self._create.setObjectName("create")
        self._create.setToolTip(
            "Process all pages, review title and date, then save the PDF (Ctrl+S).\n"
            "Right-click a page to start a new document with it: each document becomes its own PDF."
        )
        self._create.clicked.connect(self.create_requested)
        self._progress = QProgressBar()
        self._progress.setObjectName("exportProgress")
        self._progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._action = QStackedLayout()
        self._action.addWidget(self._create)
        self._action.addWidget(self._progress)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.addLayout(status)
        layout.addWidget(self._pages)
        layout.addWidget(self._status)
        layout.addLayout(self._action)
        self.show_state(page_count=0, document_count=0, busy=False)

    def show_capabilities(self, ocr: Capability, ai: Capability) -> None:
        """Show whether OCR and AI naming will run."""
        for label, capability in ((self._ocr, ocr), (self._ai, ai)):
            label.setText(f"{'✓' if capability.ready else '–'}  {capability.text}")
            set_style_state(label, CAPABILITY_STATE, "ok" if capability.ready else "off")

    def show_status(self, message: str, *, error: bool, fraction: float | None) -> None:
        """Keep the current task or result next to the button, including long file names."""
        if fraction is not None:
            if self._action.currentWidget() is self._progress:
                self._progress.setValue(round(fraction * 100))
            else:
                message = f"{message} · {fraction:.0%}"
        self._status.setToolTip(message)
        width = self._create.width()
        self._status.setText(self._status.fontMetrics().elidedText(message, Qt.TextElideMode.ElideMiddle, width))
        self._status.setVisible(message != "Ready")
        set_style_state(self._status, "status", "error" if error else "normal")

    def start_export(self, label: str) -> None:
        """Turn the Create PDF button into a progress indicator for this phase."""
        self._progress.setFormat(f"{label}  ·  %p%")
        self._progress.setValue(0)
        self._action.setCurrentWidget(self._progress)

    def show_state(self, *, page_count: int, document_count: int, busy: bool) -> None:
        """Update the page summary, the button text and whether the button can be used."""
        pages = f"{page_count} page{'s' if page_count != 1 else ''}"
        self._pages.setVisible(not busy)
        if not busy:
            self._action.setCurrentWidget(self._create)
        if document_count > 1:
            summary = f"{pages} in {document_count} documents ready."
        elif page_count:
            summary = f"{pages} ready."
        else:
            summary = "Add photos to start a document."
        self._pages.setText(summary)
        self._create.setText(CREATE_TEXT if document_count <= 1 else f"{CREATE_MARK}  Create {document_count} PDFs")
        self._create.setEnabled(page_count > 0 and not busy)
