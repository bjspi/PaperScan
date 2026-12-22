"""Behaviour of the main window: adding, editing and saving pages without losing work."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from paperscan.gui import main_window
from paperscan.gui.export_dialog import ExportDialog
from paperscan.gui.main_window import MainWindow
from paperscan.imaging.filters import FilterMode, FilterSettings
from paperscan.settings import AppSettings, SettingsStore, with_setting

TIMEOUT_SECONDS = 20
NO_BUTTON, NO_KEY = Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier


def _wait_until(done: Callable[[], bool]) -> None:
    """Run the event loop until ``done``."""
    end = time.monotonic() + TIMEOUT_SECONDS
    while not done():
        assert time.monotonic() < end, "timed out"
        QApplication.processEvents()
        time.sleep(0.005)


@pytest.fixture
def window(qt_app: QApplication, tmp_path: Path, offline_settings: AppSettings, monkeypatch: pytest.MonkeyPatch) -> Iterator[MainWindow]:
    settings = with_setting(offline_settings, "open_after_export", False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    window = MainWindow(SettingsStore(tmp_path / "config.json"), settings)
    window.resize(1300, 800)
    window.show()
    yield window
    _wait_until(lambda: not window._busy_jobs and not window._preview_running)
    window._session.clear()
    window.close()
    window.deleteLater()


def _load(window: MainWindow, *paths: Path) -> None:
    window._load_paths(list(paths))
    _wait_until(lambda: not window._busy_jobs)


def _modes(window: MainWindow) -> list[FilterMode]:
    return [page.edit.filter.mode for page in window._session.scan_pages()]


def test_photos_can_be_dropped_on_every_view(window: MainWindow, document_photo_file: Path) -> None:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(document_photo_file))])
    for count, view in enumerate((window._editor.viewport(), window._strip.viewport(), window._preview._canvas.viewport()), start=1):
        enter = QDragEnterEvent(QPoint(20, 20), Qt.DropAction.CopyAction, mime, NO_BUTTON, NO_KEY)
        enter.ignore()
        QApplication.sendEvent(view, enter)
        assert enter.isAccepted()
        QApplication.sendEvent(view, QDropEvent(QPointF(20, 20), Qt.DropAction.CopyAction, mime, NO_BUTTON, NO_KEY))
        _wait_until(lambda count=count: len(window._session) == count and not window._busy_jobs)


def test_broken_photo_does_not_stop_the_others(window: MainWindow, document_photo_file: Path, tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a photo")
    _load(window, broken, document_photo_file)
    assert [page.source for page in window._session.scan_pages()] == [document_photo_file]


def test_switching_off_only_this_page_keeps_the_other_pages(window: MainWindow, document_photo_file: Path) -> None:
    _load(window, document_photo_file)
    _load(window, document_photo_file)
    window._filters._only_this_page.setChecked(True)
    window._filter_edited(FilterSettings(mode=FilterMode.BLACK_WHITE), True)
    assert _modes(window) == [FilterMode.DOCUMENT, FilterMode.BLACK_WHITE]
    window._filters._only_this_page.setChecked(False)
    assert _modes(window) == [FilterMode.DOCUMENT, FilterMode.DOCUMENT]


def test_undo_brings_back_a_removed_page_with_its_edits(window: MainWindow, document_photo_file: Path) -> None:
    _load(window, document_photo_file)
    window._rotate(clockwise=True)
    edited = window._session.scan_pages()
    window._remove_page()
    assert not len(window._session)
    window._actions["undo"].trigger()
    assert window._session.scan_pages() == edited and window._current == 0
    window._actions["undo"].trigger()
    window._actions["undo"].trigger()
    assert window._session.scan_pages() != edited
    assert not window._actions["undo"].isEnabled()


def test_page_dropped_between_two_pages_lands_there(window: MainWindow, document_photo_file: Path) -> None:
    for _ in range(4):
        _load(window, document_photo_file)
    strip = window._strip
    moves: list[tuple[int, int, int]] = []
    strip.page_moved.disconnect()
    strip.page_moved.connect(lambda *move: moves.append(move))
    gap = strip.visualItemRect(strip.item(1)).bottom() + 1
    for source in (0, 3):
        strip._drag_source = source
        strip.dropEvent(QDropEvent(QPointF(40, gap), Qt.DropAction.MoveAction, QMimeData(), NO_BUTTON, NO_KEY))
    assert moves == [(0, 1, 1), (3, 2, 1)]


def test_number_being_typed_is_used_by_the_export(window: MainWindow, document_photo_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    used = []
    monkeypatch.setattr(main_window, "prepare_documents", lambda _documents, settings, *_args: used.append(settings.jpeg.quality) or [])
    monkeypatch.setattr(window, "_review_export", lambda _prepared: None)
    _load(window, document_photo_file)
    window.activateWindow()
    window._output._quality.setFocus()
    window._output._quality.setText("51")
    window._export()
    _wait_until(lambda: not window._busy_jobs)
    assert used == [51]


def test_cancelled_and_failed_saves_keep_the_prepared_document(
    window: MainWindow, document_photo_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the folder should be")
    target = tmp_path / "pdfs"
    titles: list[str] = []
    steps: list[tuple[Path, bool]] = [(target, False), (blocked, True), (target, True)]

    def review(dialog: ExportDialog) -> bool:
        folder, accepted = steps.pop(0)
        form = dialog._forms[0]
        titles.append(form.choice().title)
        form._title.setText("Heating bill")
        dialog._folder.setText(str(folder))
        return accepted

    prepared = []
    original = main_window.prepare_documents
    monkeypatch.setattr(main_window, "prepare_documents", lambda *args: prepared.append(1) or original(*args))
    monkeypatch.setattr(ExportDialog, "exec", review)
    _load(window, document_photo_file)
    window._export()
    _wait_until(lambda: len(steps) == 2 and not window._busy_jobs)
    window._export()
    _wait_until(lambda: not steps and not window._busy_jobs)
    assert titles == ["Scan", "Heating bill", "Heating bill"]
    assert len(prepared) == 1
    assert len(list(target.glob("* Heating bill.pdf"))) == 1
    assert window._pages_saved()


def test_closing_the_app_closes_the_settings_window(window: MainWindow) -> None:
    settings_window = window._open_settings()
    window.close()
    assert not settings_window.isVisible()
