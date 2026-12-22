"""Main window: one or more documents, from photos to a saved PDF.

The window wires widgets to the :class:`DocumentSession` and runs every slow
step (loading, detection, previews, phone access, export) as a background task.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QPoint, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QDragEnterEvent, QDropEvent, QImage, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from paperscan.analysis.vision import PROVIDER_LABELS, AnalysisProvider, available_providers
from paperscan.app_paths import APP_NAME, LOG_FILE
from paperscan.capture.adb_import import PhoneNotFoundError, RemotePhoto
from paperscan.capture.photo_files import PHOTO_EXTENSIONS, SERIES_GAP, collect_photos
from paperscan.comparison import rate_renders, render_page_variants
from paperscan.gui.compare_dialog import CompareDialog
from paperscan.gui.corner_editor import CornerEditor
from paperscan.gui.export_dialog import DocumentReview, ExportDialog
from paperscan.gui.filter_panel import FilterPanel
from paperscan.gui.image_view import ImageView
from paperscan.gui.images import image_to_pixmap, to_qimage
from paperscan.gui.line_icons import LineIcon, line_icon
from paperscan.gui.output_panel import OutputPanel
from paperscan.gui.page_strip import STRIP_WIDTH, PageStrip
from paperscan.gui.page_toolbar import PageAction, PageToolbar
from paperscan.gui.phone_connection import PhoneSearchDialog, SearchOutcome, find_phone
from paperscan.gui.phone_dialog import PhoneDialog
from paperscan.gui.settings_window import SettingsWindow
from paperscan.gui.setup_panel import SetupPanel
from paperscan.gui.tasks import start_task
from paperscan.gui.theme import palette, resolve_dark, set_style_state
from paperscan.gui.window_size import resize_within_screen
from paperscan.gui.workflow_panel import Capability, WorkflowPanel
from paperscan.imaging.filter_variants import preset_variants
from paperscan.imaging.filters import FilterSettings
from paperscan.imaging.geometry import Quad
from paperscan.ocr.recognition import missing_languages
from paperscan.pipeline import (
    ExportChoice,
    ExportDraft,
    ScanPage,
    prepare_documents,
    reanalyse,
    suggested_choice,
    write_export,
)
from paperscan.platform_tools import Tool, find_tool
from paperscan.session import DocumentSession, LoadedPhotos, SessionPage, full_photo, load_session_pages, render_final, render_preview
from paperscan.settings import AppSettings, SettingsStore, with_setting

log = logging.getLogger(__name__)

#: Delay before re-rendering the preview after an edit, in milliseconds.
PREVIEW_DEBOUNCE_MS = 120
WINDOW_GEOMETRY = "main/geometry"
INITIAL_SIZE = QSize(1400, 860)
#: Where photos were last picked, and the missing tools the user did not want to install.
PHOTO_FOLDER = "main/photo_folder"
DECLINED_TOOLS = "setup/declined_tools"
TOOLBAR_ICON_SIZE = 18
BRAND_ICON_SIZE = 22
BRAND_MARGINS = (6, 0, 10, 0)
#: Gap around the work area, so it reads as a surface of its own below the header.
WORKSPACE_MARGINS = (12, 12, 12, 10)
#: Settings edited directly in the output panel.
OUTPUT_PANEL_PATHS = ("max_edge", "jpeg.quality")
#: Settings remembered from the save dialog.
EXPORT_DIALOG_PATHS = ("output_dir", "open_after_export", "default_filter")
#: Longest edge of page strip thumbnails.
THUMBNAIL_EDGE = 320
#: Longest edge of phone photo previews when no EXIF thumbnail is embedded.
PHONE_THUMBNAIL_EDGE = 400
FILTER_PANEL_WIDTH = 380
#: Initial editor/preview split (only the ratio matters): the finished page gets more room.
EDITOR_SHARE = 2
PREVIEW_SHARE = 3
#: Pixels per share for the initial splitter sizes (Qt ignores tiny values before the window is shown).
SPLIT_UNIT = 300
PROGRESS_STEPS = 1000
PROGRESS_BAR_WIDTH = 180
PROGRESS_BAR_HEIGHT = 6
PHOTO_FILE_FILTER = f"Photos ({' '.join(f'*{extension}' for extension in PHOTO_EXTENSIONS)})"
EMPTY_HINT = "Drop photos or a folder here,\nor add them from the phone."


@dataclass(frozen=True)
class ToolbarEntry:
    """One action of the main toolbar."""

    key: str
    text: str
    icon: LineIcon
    handler: Callable[[], object]
    shortcut: str


@dataclass(frozen=True)
class _ExportJob:
    """The session's documents as an export started (pages may change while it runs)."""

    documents: list[list[ScanPage]]
    #: The phone photos behind each document, for deleting them once it is saved.
    phone_photos: list[list[RemotePhoto]]
    #: Documents of the same export that were already saved before one failed.
    saved_before: list[list[ScanPage]] = field(default_factory=list)


@dataclass(frozen=True)
class _PreparedExport:
    """Processed documents waiting to be saved, with the names as entered so far.

    Kept when the save dialog is cancelled or saving fails, so minutes of OCR and AI are not repeated.
    """

    job: _ExportJob
    settings: AppSettings
    drafts: list[ExportDraft]
    choices: list[ExportChoice]


@dataclass(frozen=True)
class _SaveRequest:
    """An export confirmed in the save dialog."""

    prepared: _PreparedExport
    output_dir: Path
    open_after: bool
    delete_from_phone: bool


@dataclass(frozen=True)
class _SaveOutcome:
    """The PDFs written for a save request; saving stops at the first failure."""

    #: One file per saved document, in document order (the first ``len(targets)`` documents).
    targets: list[Path]
    error: str = ""


class MainWindow(QMainWindow):
    """Collects pages, lets the user edit them and exports one PDF."""

    def __init__(self, store: SettingsStore, settings: AppSettings) -> None:
        """Build the window for an empty document."""
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self._window_state = QSettings(str(store.path.with_name("window.ini")), QSettings.Format.IniFormat)
        self.setAcceptDrops(True)
        self._store = store
        self._settings = settings
        self._session = DocumentSession(settings.default_filter)
        self._current = -1
        self._preview_generation = 0
        self._preview_running = False
        self._detail_requested = False
        #: Thumbnail of every page as it is now; None while it is being rendered.
        self._thumbnails: dict[ScanPage, QPixmap | None] = {}
        self._busy_jobs = 0
        self._cancel_requested = threading.Event()
        self._prepared_export: _PreparedExport | None = None
        #: Documents as last saved completely; closing or starting over asks only if the pages differ.
        self._saved_documents: list[list[ScanPage]] = []
        self._settings_window: SettingsWindow | None = None
        self._preview_timer = QTimer(self, singleShot=True, interval=PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._render_current_preview)
        self._preview_timer.timeout.connect(self._load_detail)
        self._icon_color = palette(resolve_dark(settings.color_theme))["icon"]
        self._build_ui()
        self._update_actions()
        geometry = self._window_state.value(WINDOW_GEOMETRY)
        if not isinstance(geometry, QByteArray) or not self.restoreGeometry(geometry):
            resize_within_screen(self, INITIAL_SIZE)

    # --- Construction ---------------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Toolbar, page strip, editor, preview, filter panel and status bar."""
        self.addToolBar(self._build_toolbar())
        self._strip = PageStrip()
        self._strip.setFixedWidth(STRIP_WIDTH)
        self._strip.context_requested.connect(self._show_page_menu)
        self._page_toolbar = PageToolbar(self._icon_color)
        self._page_toolbar.action_requested.connect(self._page_action)
        self.addActions(self._page_toolbar.actions_for_window)
        self._strip.page_selected.connect(self._show_page)
        self._strip.selection_changed.connect(self._show_filter)
        self._strip.page_moved.connect(self._move_page)
        self._editor = CornerEditor()
        self._editor.quad_changed.connect(self._quad_edited)
        self._preview = ImageView(EMPTY_HINT)
        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(*WORKSPACE_MARGINS)
        layout.addWidget(self._strip)
        layout.addWidget(self._build_views(), 1)
        layout.addLayout(self._build_side_panel())
        self.setCentralWidget(central)
        self._build_status_bar()
        self._refresh_capabilities()

    def _build_views(self) -> QSplitter:
        """Corner editor (with the page actions above it) next to the finished-page preview."""
        views = QSplitter()
        views.setChildrenCollapsible(False)
        editor_column = QWidget()
        editor_layout = QVBoxLayout(editor_column)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(4)
        editor_layout.addWidget(self._page_toolbar)
        editor_layout.addWidget(self._editor, 1)
        views.addWidget(editor_column)
        views.addWidget(self._preview)
        views.setStretchFactor(0, EDITOR_SHARE)
        views.setStretchFactor(1, PREVIEW_SHARE)
        views.setSizes([EDITOR_SHARE * SPLIT_UNIT, PREVIEW_SHARE * SPLIT_UNIT])
        return views

    def _build_side_panel(self) -> QVBoxLayout:
        """Filter, output and workflow panels stacked on the right."""
        self._filters = FilterPanel()
        filter_area = QScrollArea()
        filter_area.setFixedWidth(FILTER_PANEL_WIDTH)
        filter_area.setWidgetResizable(True)
        filter_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        filter_area.setWidget(self._filters)
        self._filters.settings_changed.connect(self._filter_edited)
        self._filters.shared_filter_requested.connect(self._use_shared_filter)
        self._filters.compare_requested.connect(self._compare_filters)
        self._filters.show_settings(self._session.shared_filter, own_filter=False)
        self._output = OutputPanel()
        self._output.setFixedWidth(FILTER_PANEL_WIDTH)
        self._output.show_values(self._settings.max_edge, self._settings.jpeg.quality)
        self._output.changed.connect(self._output_edited)
        self._workflow = WorkflowPanel()
        self._workflow.setFixedWidth(FILTER_PANEL_WIDTH)
        self._workflow.create_requested.connect(self._export)
        side = QVBoxLayout()
        side.addWidget(filter_area, 1)
        side.addWidget(self._output)
        side.addWidget(self._workflow)
        return side

    def _build_toolbar(self) -> QToolBar:
        """Create the app header: brand, adding pages, comparing, and app-wide actions on the right.

        Page actions live above the editor, the export in the workflow panel, so the header
        only holds what starts or frames the work.
        """
        toolbar = QToolBar("Main")
        toolbar.setObjectName("mainToolbar")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toolbar.setIconSize(QSize(TOOLBAR_ICON_SIZE, TOOLBAR_ICON_SIZE))
        self._actions: dict[str, QAction] = {}
        add_pages = [
            ToolbarEntry("phone", "From phone", LineIcon.PHONE, self._import_from_phone, "Ctrl+P"),
            ToolbarEntry("files", "Add photos", LineIcon.ADD_PHOTOS, self._add_photos, "Ctrl+O"),
            ToolbarEntry("folder", "Add folder", LineIcon.ADD_FOLDER, self._add_folder, "Ctrl+Shift+O"),
        ]
        review = [
            ToolbarEntry("compare", "Compare filters", LineIcon.COMPARE, self._compare_filters, "Ctrl+K"),
            ToolbarEntry("undo", "Undo", LineIcon.UNDO, self._undo, "Ctrl+Z"),
        ]
        app_wide = [
            ToolbarEntry("new", "New document", LineIcon.NEW_DOCUMENT, self._new_document, "Ctrl+N"),
            ToolbarEntry("settings", "Settings", LineIcon.SETTINGS, self._open_settings, "Ctrl+,"),
        ]
        toolbar.addWidget(_toolbar_brand())
        for group in (add_pages, review):
            toolbar.addSeparator()
            self._add_toolbar_entries(toolbar, group)
        toolbar.addWidget(_toolbar_spacer())
        self._add_toolbar_entries(toolbar, app_wide)
        export = QAction("Create PDF", self)
        export.setShortcut(QKeySequence("Ctrl+S"))
        export.triggered.connect(self._export)
        self.addAction(export)
        self._actions["export"] = export
        return toolbar

    def _add_toolbar_entries(self, toolbar: QToolBar, entries: list[ToolbarEntry]) -> None:
        """Add one action per entry and remember it under its key."""
        for entry in entries:
            action = QAction(line_icon(entry.icon, self._icon_color, TOOLBAR_ICON_SIZE), entry.text, self)
            action.triggered.connect(entry.handler)
            action.setShortcut(QKeySequence(entry.shortcut))
            action.setToolTip(f"{entry.text} ({entry.shortcut})")
            toolbar.addAction(action)
            self._actions[entry.key] = action

    def _build_status_bar(self) -> None:
        """Status text, progress bar and cancel button."""
        self._status = QLabel("Ready")
        self._status.setObjectName("statusText")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setMinimumWidth(0)
        self._status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._progress = QProgressBar()
        self._progress.setObjectName("statusProgress")
        self._progress.setRange(0, PROGRESS_STEPS)
        self._progress.setTextVisible(False)
        self._progress.setFixedSize(PROGRESS_BAR_WIDTH, PROGRESS_BAR_HEIGHT)
        self._progress.hide()
        self._cancel = QPushButton("Cancel")
        self._cancel.setObjectName("link")
        self._cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel.clicked.connect(self._request_cancel)
        self._cancel.hide()
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.addWidget(self._status, 1)
        bar.addPermanentWidget(self._progress)
        bar.addPermanentWidget(self._cancel)

    # --- First start ----------------------------------------------------------------------------

    def offer_setup_if_needed(self) -> None:
        """Offer the setup assistant when tools are missing (once: a "No" is remembered for these tools)."""
        missing = SetupPanel(lambda: self._settings).missing_required()
        names = ", ".join(tool.value for tool in missing)
        if not missing or self._window_state.value(DECLINED_TOOLS) == names:
            return
        answer = QMessageBox.question(self, "Set up tools", f"Not installed yet: {names}.\n\nOpen the setup assistant to install them?")
        if answer == QMessageBox.StandardButton.Yes:
            self._open_settings().open_tools_page()
        else:
            self._window_state.setValue(DECLINED_TOOLS, names)

    # --- Adding pages ---------------------------------------------------------------------------

    def _add_photos(self) -> None:
        """Pick photo files."""
        files, _ = QFileDialog.getOpenFileNames(self, "Add photos", self._photo_folder(), PHOTO_FILE_FILTER)
        if files:
            self._window_state.setValue(PHOTO_FOLDER, str(Path(files[0]).parent))
        self._load_paths([Path(file) for file in files])

    def _add_folder(self) -> None:
        """Add every photo of a folder, oldest first."""
        folder = QFileDialog.getExistingDirectory(self, "Add folder", self._photo_folder())
        if folder:
            self._window_state.setValue(PHOTO_FOLDER, folder)
            self._load_paths([Path(folder)])

    def _photo_folder(self) -> str:
        """Return the folder photos were last picked from ("" at first)."""
        return str(self._window_state.value(PHOTO_FOLDER) or "")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 - Qt API
        """Accept dropped files and folders."""
        if not self._busy_jobs and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 - Qt API
        """Add dropped photos and the photos of dropped folders."""
        if self._busy_jobs:
            event.ignore()
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        # Ask questions only after the drop is over: a dialog in here would freeze the Explorer or Finder.
        QTimer.singleShot(0, lambda: self._load_paths(paths))

    def _import_from_phone(self) -> None:
        """List the phone's newest photos in the background, then let the user pick."""
        settings = self._settings

        def work(_progress: Callable[[str, float], None]) -> list[RemotePhoto]:
            client = settings.phone.adb_client()
            return client.list_photos(settings.phone.camera_dir, settings.phone.list_count)

        self._run("Reading the phone …", work, self._choose_phone_photos, self._phone_unavailable)

    def _phone_unavailable(self, error: Exception) -> None:
        """Keep looking for the phone in a dialog; continue the import once it appears."""
        if not isinstance(error, PhoneNotFoundError):
            self._task_failed(error)
            return
        self._set_status("No phone found")
        dialog = PhoneSearchDialog(str(error), lambda: find_phone(self._settings.phone), self)
        dialog.exec()
        match dialog.outcome():
            case SearchOutcome.FOUND:
                self._import_from_phone()
            case SearchOutcome.OPEN_SETTINGS:
                self._open_settings().open_phone_page()
            case SearchOutcome.CANCELLED:
                self._set_status("Ready")

    def _choose_phone_photos(self, photos: list[RemotePhoto]) -> None:
        """Show the phone dialog and pull the chosen photos."""
        if not photos:
            QMessageBox.information(self, "Phone", "No photos found in the camera folder.")
            return
        settings = self._settings
        client = settings.phone.adb_client()
        import_dir = Path(settings.import_dir).expanduser()
        dialog = PhoneDialog(photos, lambda photo: client.thumbnail(photo, import_dir, PHONE_THUMBNAIL_EDGE), self)
        chosen = dialog.selected_photos() if dialog.exec() else []
        dialog.deleteLater()
        if not chosen:
            return

        def work(progress: Callable[[str, float], None]) -> list[tuple[Path, RemotePhoto]]:
            pulled = []
            for number, photo in enumerate(chosen):
                if self._cancel_requested.is_set():
                    raise CancelledError("Import cancelled")
                progress(f"Copying {photo.name}", number / len(chosen))
                pulled.append((client.pull(photo, import_dir), photo))
            return pulled

        self._run("Copying photos …", work, lambda pulled: self._load_paths([path for path, _ in pulled], dict(pulled)), cancellable=True)

    def _load_paths(self, paths: list[Path], remotes: dict[Path, RemotePhoto] | None = None) -> None:
        """Load photos (folders are expanded), detect their pages and append them by capture time.

        ``remotes`` maps phone imports, which already come in page order.
        """
        if not paths:
            return
        start_over = self._ask_start_over()
        if start_over is None:
            return
        settings, cancel = self._settings, self._cancel_requested

        def work(progress: Callable[[str, float], None]) -> LoadedPhotos:
            photos = paths if remotes else collect_photos(paths)
            return load_session_pages(photos, settings, remotes or {}, progress, cancel)

        self._run("Loading photos …", work, lambda loaded: self._photos_loaded(loaded, start_over=start_over), cancellable=True)

    def _ask_start_over(self) -> bool | None:
        """Return whether new photos replace pages that are already saved as PDF; None cancels adding them."""
        if not len(self._session) or not self._pages_saved():
            return False
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME, "The current pages are already saved as PDF.", parent=self)
        box.setInformativeText("Start a new document with the new photos, or add them to the current pages?")
        start_new = box.addButton("New document", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Add to pages", QMessageBox.ButtonRole.ActionRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(start_new)
        box.exec()
        return None if box.clickedButton() is cancel else box.clickedButton() is start_new

    def _photos_loaded(self, loaded: LoadedPhotos, *, start_over: bool) -> None:
        """Append loaded pages, show the first new one and name the photos that could not be opened."""
        if loaded.pages:
            if start_over:
                self._session.clear()
            first_new = len(self._session)
            for page in loaded.pages:
                self._session.add(page)
            self._refresh_strip()
            self._select_page(first_new)
        elif not loaded.failures:
            self._set_status("No photos found there")
        if loaded.failures:
            self._show_error(f"{len(loaded.failures)} photo(s) could not be opened:\n\n" + "\n".join(loaded.failures))

    # --- Editing --------------------------------------------------------------------------------

    def _select_page(self, index: int) -> None:
        """Select only page ``index`` in the strip and show it."""
        self._strip.select(index)
        self._show_page(index)

    def _show_page(self, index: int) -> None:
        """Show page ``index`` in the editor, filter panel and preview."""
        self._preview.clear_image()
        if not 0 <= index < len(self._session):
            self._current = -1
            self._editor.clear_page()
            self._preview_generation += 1
            self._update_actions()
            return
        self._current = index
        self._detail_requested = False
        entry = self._session.page(index)
        edit = entry.page.edit
        self._editor.show_page(entry.preview_rgb, edit.quad.scaled(entry.preview_scale), edit.rotation)
        self._show_filter()
        self._update_actions()
        self._schedule_preview()

    def _selected_pages(self) -> list[int]:
        """Return the pages that rotation and filter changes apply to."""
        return self._strip.selected_pages() if self._current >= 0 else []

    def _show_filter(self) -> None:
        """Show the current page's filter; with several pages selected, changes apply to just these by default."""
        if self._current < 0:
            return
        entry = self._session.page(self._current)
        count = len(self._selected_pages())
        self._filters.show_selected_count(count)
        self._filters.show_settings(entry.page.edit.filter, own_filter=entry.own_filter or count > 1)

    def _load_detail(self) -> None:
        """Load the full photo for the loupe once per shown page (not for pages the user only passes)."""
        if self._current < 0 or self._detail_requested:
            return
        self._detail_requested = True
        entry = self._session.page(self._current)
        source = entry.page.source
        start_task(lambda _progress: to_qimage(full_photo(entry)), lambda photo: self._detail_ready(source, photo), self._task_failed)

    def _detail_ready(self, source: Path, photo: QImage) -> None:
        """Give the loupe the full-resolution photo if its page is still shown (pages may have moved)."""
        if self._current < 0 or self._session.page(self._current).page.source != source:
            return
        entry = self._session.page(self._current)
        self._editor.set_detail_image(photo, 1 / entry.preview_scale)

    def _quad_edited(self, preview_quad: Quad) -> None:
        """Store the dragged outline in source coordinates."""
        if self._current < 0:
            return
        entry = self._session.page(self._current)
        self._checkpoint()
        self._session.set_quad(self._current, preview_quad.scaled(1 / entry.preview_scale))
        self._schedule_preview()

    def _filter_edited(self, settings: FilterSettings, only_selected: bool) -> None:
        """Apply a filter change to the selected pages or to every page that follows the shared filter."""
        self._checkpoint()
        for index in self._selected_pages():
            if only_selected:
                self._session.set_filter(index, settings, only_this_page=True)
            else:
                self._session.follow_shared_filter(index)
        if not only_selected:
            self._session.set_filter(None, settings, only_this_page=False)
        self._schedule_preview()

    def _use_shared_filter(self) -> None:
        """Drop the own filters of the selected pages; the other pages keep theirs."""
        if self._current < 0:
            return
        self._checkpoint()
        for index in self._selected_pages():
            self._session.follow_shared_filter(index)
        self._filters.show_settings(self._session.shared_filter, own_filter=False)
        self._schedule_preview()

    def _checkpoint(self) -> None:
        """Make the edit that follows undoable."""
        self._session.checkpoint()
        self._actions["undo"].setEnabled(True)

    def _undo(self) -> None:
        """Take back the last edit; a page that comes back is shown, otherwise the selection stays."""
        returned = self._session.undo()
        self._refresh_strip()
        if returned is None:
            self._show_page(self._current)
        else:
            self._select_page(returned)
        if self._current < 0:
            self._filters.show_settings(self._session.shared_filter, own_filter=False)
        self._set_status("Undone")

    def _page_action(self, action: PageAction) -> None:
        """Run an action on the current page (rotation: on all selected pages)."""
        handlers: dict[PageAction, Callable[[], None]] = {
            PageAction.ROTATE_LEFT: lambda: self._rotate(clockwise=False),
            PageAction.ROTATE_RIGHT: lambda: self._rotate(clockwise=True),
            PageAction.DETECT_EDGES: self._detect_again,
            PageAction.WHOLE_PHOTO: self._use_full_photo,
            PageAction.SHRINK: lambda: self._resize_outline(inward=True),
            PageAction.EXPAND: lambda: self._resize_outline(inward=False),
            PageAction.REMOVE: self._remove_page,
        }
        handlers[action]()

    def _show_page_menu(self, position: QPoint) -> None:
        """Right-click menu on a page thumbnail (the clicked page is already the current one)."""
        index = self._current
        in_first_document = index in self._session.document_ranges()[0]
        menu = QMenu(self)
        menu.addActions(self._page_toolbar.actions_for_window)
        menu.addSeparator()
        entries = [
            ("New document starting with this page", self._split_document, index > 0 and not self._session.starts_document(index)),
            ("Join with the previous document", self._join_document, not in_first_document),
            ("Split at pauses between photos", self._split_at_pauses, len(self._session) > 1),
        ]
        for text, handler, enabled in entries:
            action = menu.addAction(text)
            action.triggered.connect(handler)
            action.setEnabled(enabled)
        menu.exec(position)

    def _split_document(self) -> None:
        """Make the current page (and the pages after it in its document) a new document."""
        self._checkpoint()
        self._session.split_before(self._current)
        self._documents_changed()

    def _join_document(self) -> None:
        """Merge the current page's document into the one before it."""
        self._checkpoint()
        self._session.join_with_previous(self._current)
        self._documents_changed()

    def _split_at_pauses(self) -> None:
        """Start a new document wherever photos were taken minutes apart."""
        self._checkpoint()
        count = self._session.split_at_pauses(SERIES_GAP)
        minutes = int(SERIES_GAP.total_seconds() // 60)
        self._documents_changed()
        self._set_status(f"{count} document(s) · split where photos are more than {minutes} minutes apart")

    def _documents_changed(self) -> None:
        """Show the new split in the strip and the workflow panel."""
        self._refresh_strip()
        count = len(self._session.document_ranges())
        self._set_status(f"{count} documents · each becomes its own PDF" if count > 1 else "One document")

    def _rotate(self, *, clockwise: bool) -> None:
        """Turn all selected pages as one undoable edit."""
        pages = self._selected_pages()
        if not pages:
            return
        self._checkpoint()
        for index in pages:
            self._session.rotate(index, clockwise)
        self._editor.set_rotation(self._session.page(self._current).page.edit.rotation)
        self._schedule_preview()
        if len(pages) > 1:
            self._set_status(f"{len(pages)} pages rotated")

    def _resize_outline(self, *, inward: bool) -> None:
        """Nudge the outline without rebuilding the editor or resetting the zoom."""
        self._checkpoint()
        self._session.resize_outline(self._current, inward=inward)
        self._show_outline()

    def _show_outline(self) -> None:
        """Reflect the stored, clamped outline in both views."""
        entry = self._session.page(self._current)
        self._editor.set_quad(entry.page.edit.quad.scaled(entry.preview_scale))
        self._schedule_preview()

    def _detect_again(self) -> None:
        """Re-run border detection on the current page."""
        if self._current >= 0:
            self._checkpoint()
            self._session.reset_quad(self._current, self._settings)
            self._show_outline()

    def _use_full_photo(self) -> None:
        """Use the whole photo as the page (no cropping)."""
        if self._current >= 0:
            self._checkpoint()
            self._session.full_quad(self._current)
            self._show_outline()

    def _remove_page(self) -> None:
        """Remove the current page."""
        if self._current < 0:
            return
        self._checkpoint()
        self._session.remove(self._current)
        self._refresh_strip()
        self._select_page(min(self._current, len(self._session) - 1))
        self._set_status("Page removed · Ctrl+Z brings it back")

    def _move_page(self, source: int, target: int, beside: int) -> None:
        """Reorder pages after a drag in the strip."""
        self._checkpoint()
        self._session.move(source, target, beside)
        self._refresh_strip()
        self._select_page(target)

    def _new_document(self) -> None:
        """Start over with an empty document."""
        if not self._may_discard_pages("New document"):
            return
        self._session.clear()
        self._prepared_export = None
        self._refresh_strip()
        self._select_page(-1)

    def _compare_filters(self) -> None:
        """Open the comparison at once and render the preset variants of the current page in the background."""
        if self._current < 0:
            return
        page = self._session.page(self._current).page
        settings = self._settings
        variants = preset_variants()
        dialog = CompareDialog(variants, settings.ai.provider.enabled, self)
        # Results go to the dialog's own methods: Qt drops them once the closed dialog is deleted.
        start_task(lambda _progress: render_page_variants(page, variants), dialog.show_renders, dialog.render_failed)

        def rate() -> None:
            renders = dialog.renders()
            start_task(lambda _progress: rate_renders(renders, settings), dialog.show_rating, dialog.rating_failed)

        dialog.rating_requested.connect(rate)
        accepted = dialog.exec()
        chosen = dialog.selected_variant()
        # The renderings of all variants are large; free them instead of keeping the dialog as a child.
        dialog.deleteLater()
        if not accepted:
            return
        # Same path as an edit in the filter panel: several selected pages get it as their own filter; otherwise
        # it becomes the shared filter, which the current page follows again.
        count = len(self._selected_pages())
        self._filter_edited(chosen.settings, only_selected=count > 1)
        self._show_filter()
        target = f"{count} selected pages" if count > 1 else "all pages"
        self._set_status(f"Filter variant {chosen.number} ({chosen.name}) applied to {target}")

    # --- Previews -------------------------------------------------------------------------------

    def _schedule_preview(self) -> None:
        """Re-render the current preview shortly (coalesces fast edits)."""
        if self._current < 0:
            return
        self._preview_generation += 1
        self._preview.rendering()
        self._preview_timer.start()

    def _render_current_preview(self) -> None:
        """Run at most one full render. Edits replace the pending request."""
        if self._current < 0 or self._preview_running:
            return
        self._preview_running = True
        generation = self._preview_generation
        entry = self._session.page(self._current)
        max_edge = self._settings.max_edge or None

        def finished(result: QImage | Exception) -> None:
            self._preview_running = False
            if generation != self._preview_generation:
                if not self._preview_timer.isActive():
                    self._render_current_preview()
                return
            if isinstance(result, Exception):
                self._preview.clear_image()
                self._task_failed(result)
                return
            self._preview.set_image(image_to_pixmap(result))

        start_task(lambda _progress: to_qimage(render_final(entry, max_edge)), finished, finished)
        self._refresh_thumbnails()

    def _refresh_thumbnails(self) -> None:
        """Render the thumbnails of new and changed pages, after the same debounce as the preview."""
        entries = self._session.pages
        self._thumbnails = {entry.page: self._thumbnails[entry.page] for entry in entries if entry.page in self._thumbnails}
        for entry in entries:
            if entry.page not in self._thumbnails:
                self._thumbnails[entry.page] = None
                self._render_thumbnail(entry)
        self._show_thumbnails()

    def _render_thumbnail(self, entry: SessionPage) -> None:
        """Render one thumbnail; it is dropped if the page has changed again by the time it is ready."""

        def ready(image: QImage) -> None:
            if entry.page in self._thumbnails:
                self._thumbnails[entry.page] = image_to_pixmap(image)
                self._show_thumbnails(entry.page)

        start_task(lambda _progress: to_qimage(render_preview(entry, max_edge=THUMBNAIL_EDGE)), ready, self._task_failed)

    def _show_thumbnails(self, only: ScanPage | None = None) -> None:
        """Put the finished thumbnails (or that of page ``only``) into their rows."""
        for index, page in enumerate(self._session.scan_pages()):
            pixmap = self._thumbnails.get(page) if only is None or page == only else None
            if pixmap is not None:
                self._strip.set_thumbnail(index, pixmap)

    def _refresh_strip(self) -> None:
        """Match the strip to the session's pages and documents."""
        self._strip.set_page_count(len(self._session))
        self._strip.set_documents(self._session.document_ranges())
        self._show_thumbnails()
        self._update_actions()

    # --- Export ---------------------------------------------------------------------------------

    def _export(self) -> None:
        """Process every document in the background, then let the user review them together."""
        if not len(self._session):
            return
        # A number still being typed counts, too: moving the focus makes its field publish the value.
        self._strip.setFocus()
        job = _ExportJob(
            documents=self._session.document_pages(),
            phone_photos=[self._session.phone_photos(pages) for pages in self._session.document_ranges()],
        )
        settings = self._settings
        waiting = self._prepared_export
        if waiting is not None and waiting.job == job and waiting.settings == settings:
            self._review_export(waiting)
            return
        label = "Creating PDF" if len(job.documents) == 1 else f"Creating {len(job.documents)} PDFs"
        self._workflow.start_export(label)
        self._run(
            f"{label} …",
            lambda progress: prepare_documents(job.documents, settings, progress, self._cancel_requested),
            lambda drafts: self._review_export(
                _PreparedExport(job, settings, drafts, [suggested_choice(draft, settings.file_date_style) for draft in drafts])
            ),
            cancellable=True,
        )

    def _request_cancel(self) -> None:
        """Stop the running job; the status shows at once that the click arrived."""
        self._cancel_requested.set()
        self._cancel.setEnabled(False)
        self._set_status("Cancelling …")

    def _review_export(self, prepared: _PreparedExport) -> None:
        """Show every document's suggestion (AI on request) and write the PDFs once confirmed."""
        job, settings = prepared.job, prepared.settings
        providers = available_providers(settings.ai.provider)
        preferred = settings.ai.provider.provider if settings.ai.provider.enabled else next(iter(providers), AnalysisProvider.NONE)
        dialog = ExportDialog(
            [_document_review(draft, choice, settings) for draft, choice in zip(prepared.drafts, prepared.choices, strict=True)],
            Path(self._settings.output_dir).expanduser(),
            open_after=self._settings.open_after_export,
            style=settings.file_date_style,
            providers=providers,
            preferred=preferred,
            phone_photo_count=len({photo.path for photos in job.phone_photos for photo in photos}),
            parent=self,
        )
        current = list(prepared.drafts)
        reviewing = True

        def ask_ai(index: int, provider: AnalysisProvider) -> None:
            ai_settings = with_setting(settings, "ai.provider.provider", provider)

            def reanalysed(new_draft: ExportDraft) -> None:
                if not reviewing:
                    return
                current[index] = new_draft
                dialog.apply_suggestion(index, suggested_choice(new_draft, settings.file_date_style))

            start_task(
                lambda _progress: reanalyse(current[index], ai_settings),
                reanalysed,
                lambda error: dialog.ai_failed(index, str(error)) if reviewing else None,
            )

        dialog.ai_requested.connect(ask_ai)
        accepted = dialog.exec()
        reviewing = False
        dialog.deleteLater()
        reviewed = replace(prepared, drafts=current, choices=dialog.choices())
        if not accepted:
            self._prepared_export = reviewed
            self._set_status("Not saved · Create PDF opens the save dialog again")
            return
        self._prepared_export = None
        request = _SaveRequest(reviewed, dialog.output_dir(), open_after=dialog.open_after(), delete_from_phone=dialog.delete_from_phone())
        confirmed, choices = reviewed.drafts, reviewed.choices
        self._remember_export_choices(request.output_dir, open_after=request.open_after)
        label = "Saving PDF" if len(confirmed) == 1 else f"Saving {len(confirmed)} PDFs"
        self._workflow.start_export(label)
        self._run(
            f"{label} …",
            lambda progress: _write_documents(confirmed, choices, request.output_dir, progress),
            lambda outcome: self._documents_saved(request, outcome),
        )

    def _documents_saved(self, request: _SaveRequest, outcome: _SaveOutcome) -> None:
        """Report the written PDFs, open them if wanted and offer to delete their phone photos.

        After a failure the save dialog returns with the documents that are still unsaved.
        """
        job, targets = request.prepared.job, outcome.targets
        if outcome.error:
            self._show_error(outcome.error)
        elif targets:
            self._set_status(f"Saved: {targets[0]}" if len(targets) == 1 else f"Saved {len(targets)} PDFs in {request.output_dir}")
        if request.open_after:
            for target in targets:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        if len(targets) == len(job.documents):
            self._saved_documents = job.saved_before + job.documents
        if request.delete_from_phone:
            self._delete_phone_photos(_photos_of_saved_documents(job.phone_photos, list(range(len(targets)))))
        if outcome.error:
            self._review_export(_unsaved_rest(request.prepared, saved=len(targets)))

    def _remember_export_choices(self, output_dir: Path, *, open_after: bool) -> None:
        """Keep the folder, "open after saving" and the filter of these pages for next time."""
        settings = with_setting(with_setting(self._settings, "output_dir", str(output_dir)), "open_after_export", open_after)
        settings = with_setting(settings, "default_filter", self._session.shared_filter)
        if settings == self._settings:
            return
        self._settings_saved(settings)
        if self._settings_window is not None:
            self._settings_window.sync_fields(settings, EXPORT_DIALOG_PATHS)

    def _delete_phone_photos(self, photos: list[RemotePhoto]) -> None:
        """Delete the imported photos from the phone after one more confirmation."""
        if not photos:
            return
        names = "\n".join(photo.name for photo in photos)
        answer = QMessageBox.question(
            self,
            "Delete from phone",
            f"Permanently delete these {len(photos)} photo(s) from the phone?\n\n{names}\n\n"
            "They do not go to the gallery's trash. Local copies in the import folder are kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        settings = self._settings

        def work(progress: Callable[[str, float], None]) -> int:
            client = settings.phone.adb_client()
            for number, photo in enumerate(photos, start=1):
                progress(f"Deleting {photo.name} from the phone", number / len(photos))
                client.delete(photo)
            return len(photos)

        self._run("Deleting photos from the phone …", work, lambda count: self._set_status(f"Deleted {count} photo(s) from the phone"))

    # --- Settings -------------------------------------------------------------------------------

    def _open_settings(self) -> SettingsWindow:
        """Show the settings window (one instance; entries not saved yet stay while it is open)."""
        if self._settings_window is None:
            self._settings_window = SettingsWindow(self._settings)
            self._settings_window.saved.connect(self._settings_saved)
            self._settings_window.tools_changed.connect(self._refresh_capabilities)
        if not self._settings_window.isVisible():
            self._settings_window.load(self._settings)
        self._settings_window.show()
        self._settings_window.raise_()
        return self._settings_window

    def _settings_saved(self, settings: AppSettings) -> None:
        """Persist new settings."""
        try:
            self._store.save(settings)
        except OSError as exc:
            self._show_error(f"Settings could not be saved: {exc}")
            return
        if settings.max_edge != self._settings.max_edge:
            self._schedule_preview()
        self._settings = settings
        log.info("Settings saved")
        self._output.show_values(settings.max_edge, settings.jpeg.quality)
        self._refresh_capabilities()
        self._set_status("Settings saved")

    def _refresh_capabilities(self) -> None:
        """Show in the workflow panel whether OCR and AI naming will run on export."""
        settings = self._settings
        tesseract = find_tool(Tool.TESSERACT, settings.ocr.tesseract_path)
        if not settings.ocr.enabled:
            ocr = Capability(ready=False, text="off (Settings → Text recognition)")
        elif tesseract is None:
            ocr = Capability(ready=False, text="Tesseract missing (Settings → Tools)")
        elif missing := missing_languages(settings.ocr.languages, tesseract):
            ocr = Capability(ready=False, text=f"language data missing: {', '.join(missing)} (Settings → Tools)")
        else:
            ocr = Capability(ready=True, text=f"Tesseract · {settings.ocr.languages}")
        providers = available_providers(settings.ai.provider)
        if settings.ai.provider.enabled:
            ai = Capability(ready=True, text=f"{PROVIDER_LABELS.get(settings.ai.provider.provider, '')} names the PDF")
        elif providers:
            names = ", ".join(PROVIDER_LABELS[provider] for provider in providers)
            ai = Capability(ready=False, text=f"off · available: {names} (ask in the save dialog)")
        else:
            ai = Capability(ready=False, text="off · no AI found")
        self._workflow.show_capabilities(ocr, ai)

    def _output_edited(self, max_edge: int, quality: int) -> None:
        """Save the quick output settings right away."""
        settings = with_setting(with_setting(self._settings, "max_edge", max_edge), "jpeg.quality", quality)
        self._settings_saved(settings)
        if self._settings_window is not None:
            self._settings_window.sync_fields(settings, OUTPUT_PANEL_PATHS)

    # --- Background jobs ------------------------------------------------------------------------

    def _run(
        self,
        message: str,
        work: Callable[[Callable[[str, float], None]], Any],
        on_success: Callable[[Any], None],
        on_failure: Callable[[Exception], None] | None = None,
        *,
        cancellable: bool = False,
    ) -> None:
        """Run ``work`` in the background with status, progress and error handling.

        ``on_failure`` replaces the default error dialog for failures the caller can recover from.
        ``cancellable`` work watches ``_cancel_requested`` and raises :class:`CancelledError`.
        """
        if cancellable:
            self._cancel_requested.clear()
            self._cancel.setEnabled(True)
            self._cancel.show()
        self._busy_jobs += 1
        self._set_status(message)
        # Busy animation until the task reports a percentage (some steps, like reading the phone, never do).
        self._progress.setRange(0, 0)
        self._progress.show()
        self._update_actions()

        def finished(result: object) -> None:
            self._job_done()
            self._set_status("Ready")
            on_success(result)

        def failed(error: Exception) -> None:
            self._job_done()
            if isinstance(error, CancelledError):
                self._set_status(str(error))
                return
            (on_failure or self._task_failed)(error)

        start_task(work, finished, failed, self._show_progress)

    def _job_done(self) -> None:
        """Hide progress once no job runs."""
        self._busy_jobs -= 1
        self._cancel.hide()
        if self._busy_jobs == 0:
            self._progress.hide()
        self._update_actions()

    def _show_progress(self, message: str, fraction: float) -> None:
        """Update the status bar; the percentage goes into the text, the bar stays slim."""
        if self._cancel.isVisible() and self._cancel_requested.is_set():
            return
        self._set_status(message, fraction=fraction)
        if self._progress.maximum() == 0:
            self._progress.setRange(0, PROGRESS_STEPS)
        self._progress.setValue(round(fraction * PROGRESS_STEPS))

    def _task_failed(self, error: Exception) -> None:
        """Report a failed background task (the traceback is in the log file)."""
        self._show_error(str(error) or type(error).__name__)

    def _show_error(self, message: str) -> None:
        """Show the failure in the status bar and a dialog, pointing to the log file."""
        first_line = message.strip().splitlines()[0] if message.strip() else "Unknown error"
        self._set_status(f"Error: {first_line}", error=True)
        self._status.setToolTip(message)
        QMessageBox.warning(self, APP_NAME, f"{message}\n\nDetails are in the log file:\n{LOG_FILE}")

    def _set_status(self, text: str, *, error: bool = False, fraction: float | None = None) -> None:
        """Show ``text`` in the status bar, highlighted for errors."""
        self._workflow.show_status(text, error=error, fraction=fraction)
        self._status.setText(text if fraction is None else f"{text} · {fraction:.0%}")
        if not error:
            self._status.setToolTip("")
        set_style_state(self._status, "status", "error" if error else "normal")

    def _update_actions(self) -> None:
        """Enable actions that make sense right now."""
        has_page = self._current >= 0
        idle = self._busy_jobs == 0
        self._actions["compare"].setEnabled(has_page and idle)
        self._actions["undo"].setEnabled(idle and self._session.can_undo)
        self._page_toolbar.set_page_actions_enabled(has_page and idle)
        # While photos load or PDFs are made, the pages are fixed: edits would not reach the PDFs.
        for panel in (self._strip, self._editor, self._filters, self._output):
            panel.setEnabled(idle)
        self._actions["export"].setEnabled(idle and len(self._session) > 0)
        self._workflow.show_state(page_count=len(self._session), document_count=len(self._session.document_ranges()), busy=not idle)
        for key in ("phone", "files", "folder", "new"):
            self._actions[key].setEnabled(idle)

    def _may_discard_pages(self, title: str) -> bool:
        """Return whether the current pages may go: they are saved as they are, or the user agrees."""
        if not len(self._session) or self._pages_saved():
            return True
        buttons = QMessageBox.StandardButton
        question = "The current pages have not been saved as PDF in their current state. Discard them?"
        return QMessageBox.question(self, title, question, buttons.Discard | buttons.Cancel, buttons.Cancel) == buttons.Discard

    def _pages_saved(self) -> bool:
        """Return whether the pages are saved exactly as they are now."""
        return self._session.document_pages() == self._saved_documents

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        """Ask before unsaved settings or pages are lost, then stop a running job."""
        # An open settings window would otherwise keep the app running without its main window.
        settings_closed = self._settings_window is None or self._settings_window.close()
        if not settings_closed or not self._may_discard_pages(APP_NAME):
            event.ignore()
            return
        self._cancel_requested.set()
        self._preview_timer.stop()
        self._current = -1
        self._preview_generation += 1
        self._window_state.setValue(WINDOW_GEOMETRY, self.saveGeometry())
        self._window_state.sync()
        super().closeEvent(event)


def _write_documents(
    drafts: list[ExportDraft], choices: list[ExportChoice], output_dir: Path, progress: Callable[[str, float], None]
) -> _SaveOutcome:
    """Write the confirmed documents one after another (runs in the background)."""
    targets: list[Path] = []
    for number, (draft, choice) in enumerate(zip(drafts, choices, strict=True)):
        progress(f"Saving {choice.file_name}", number / len(drafts))
        try:
            targets.append(write_export(draft, choice, output_dir))
        except OSError as exc:
            return _SaveOutcome(targets=targets, error=f"Saving {choice.file_name} failed: {exc}")
    progress("Saved", 1.0)
    return _SaveOutcome(targets=targets)


def _document_review(draft: ExportDraft, choice: ExportChoice, settings: AppSettings) -> DocumentReview:
    """Return what the save dialog shows for one prepared document."""
    analysed = settings.ai.provider.enabled and bool(draft.analysis.title)
    return DocumentReview(
        suggestion=choice,
        page_count=len(draft.pages),
        preview_jpeg=draft.ai_images[0] if draft.ai_images else b"",
        analysed_by=settings.ai.provider.provider if analysed else None,
        analysis_error=draft.analysis_error,
    )


def _unsaved_rest(prepared: _PreparedExport, saved: int) -> _PreparedExport:
    """Return ``prepared`` without its first ``saved`` documents."""
    job = prepared.job
    rest = _ExportJob(job.documents[saved:], job.phone_photos[saved:], job.saved_before + job.documents[:saved])
    return replace(prepared, job=rest, drafts=prepared.drafts[saved:], choices=prepared.choices[saved:])


def _photos_of_saved_documents(phone_photos: list[list[RemotePhoto]], saved: list[int]) -> list[RemotePhoto]:
    """Return the phone photos that only belong to saved documents (in document order, each once).

    A photo that also backs a document which was not saved stays on the phone.
    """
    kept = {photo.path for index, photos in enumerate(phone_photos) if index not in saved for photo in photos}
    deletable: dict[str, RemotePhoto] = {}
    for index in saved:
        for photo in phone_photos[index]:
            if photo.path not in kept:
                deletable.setdefault(photo.path, photo)
    return list(deletable.values())


def _toolbar_brand() -> QWidget:
    """Return the app icon and name that open the header."""
    brand = QWidget()
    brand.setObjectName("toolbarBrand")
    layout = QHBoxLayout(brand)
    layout.setContentsMargins(*BRAND_MARGINS)
    layout.setSpacing(8)
    icon = QLabel()
    icon.setPixmap(QApplication.windowIcon().pixmap(BRAND_ICON_SIZE, BRAND_ICON_SIZE))
    name = QLabel(APP_NAME)
    name.setObjectName("brandName")
    layout.addWidget(icon)
    layout.addWidget(name)
    return brand


def _toolbar_spacer() -> QWidget:
    """Return a stretching gap that pushes the following actions to the right edge."""
    spacer = QWidget()
    spacer.setObjectName("toolbarSpacer")
    spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return spacer
