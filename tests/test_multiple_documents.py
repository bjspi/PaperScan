"""Behaviour: one import split into several documents, each exported as its own PDF."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QApplication

from paperscan.analysis.vision import AnalysisProvider
from paperscan.capture.adb_import import RemotePhoto
from paperscan.capture.photo_files import SERIES_GAP
from paperscan.export.naming import FileDateStyle
from paperscan.gui.export_dialog import DocumentReview, ExportDialog
from paperscan.gui.main_window import _photos_of_saved_documents
from paperscan.gui.toggle_switch import ToggleSwitch
from paperscan.imaging.filters import FilterSettings
from paperscan.imaging.geometry import Quad
from paperscan.pipeline import PageEdit, ScanPage, choice_for
from paperscan.session import DocumentSession, SessionPage

START = datetime(2026, 11, 12, 9, 0)
SIDE = 100


def _page(name: str, minutes: float = 0, remote: bool = False) -> SessionPage:
    """Return a tiny page photographed ``minutes`` after :data:`START`."""
    taken = START + timedelta(minutes=minutes)
    edit = PageEdit(quad=Quad.full_image(SIDE, SIDE))
    scan = ScanPage(source=Path(f"/photos/{name}.jpg"), captured_at=taken, width=SIDE, height=SIDE, edit=edit)
    photo = RemotePhoto(path=f"/sdcard/DCIM/Camera/{name}.jpg", modified=taken, size=1) if remote else None
    return SessionPage(page=scan, preview_rgb=np.zeros((10, 10, 3), np.uint8), remote=photo)


def _session(*names: str) -> DocumentSession:
    """Return a session with one page per name, all in one document."""
    session = DocumentSession(FilterSettings())
    for name in names:
        session.add(_page(name))
    return session


def _names(session: DocumentSession) -> list[list[str]]:
    """Return the page names of each document."""
    return [[page.source.stem for page in pages] for pages in session.document_pages()]


def test_split_and_join() -> None:
    session = _session("a", "b", "c", "d")
    session.split_before(2)
    assert _names(session) == [["a", "b"], ["c", "d"]]
    assert session.starts_document(2)
    session.split_before(3)
    assert _names(session) == [["a", "b"], ["c"], ["d"]]
    session.join_with_previous(3)
    assert _names(session) == [["a", "b"], ["c", "d"]]
    session.join_with_previous(0)
    assert _names(session) == [["a", "b"], ["c", "d"]]


def test_moved_page_joins_the_document_it_is_dropped_on() -> None:
    session = _session("a", "b", "c")
    session.split_before(2)
    session.move(2, 0)
    assert _names(session) == [["c", "a", "b"]]
    session.split_before(1)
    assert _names(session) == [["c"], ["a", "b"]]
    session.move(0, 2)  # dragged down onto "b": lands after it, in its document
    assert _names(session) == [["a", "b", "c"]]


def test_split_at_pauses_between_photos() -> None:
    session = DocumentSession(FilterSettings())
    for name, minutes in (("a", 0), ("b", 1), ("c", 40), ("d", 41)):
        session.add(_page(name, minutes))
    assert session.split_at_pauses(SERIES_GAP) == 2
    assert _names(session) == [["a", "b"], ["c", "d"]]


def test_only_photos_of_saved_documents_are_offered_for_deletion() -> None:
    session = DocumentSession(FilterSettings())
    for name in ("a", "b", "b", "local"):
        session.add(_page(name, remote=name != "local"))
    session.split_before(2)
    per_document = [session.phone_photos(pages) for pages in session.document_ranges()]
    assert [photo.name for photo in _photos_of_saved_documents(per_document, [0])] == ["a.jpg"]
    assert [photo.name for photo in _photos_of_saved_documents(per_document, [0, 1])] == ["a.jpg", "b.jpg"]


def test_save_dialog_returns_one_choice_per_document(qt_app: QApplication, tmp_path: Path) -> None:
    reviews = [
        DocumentReview(choice_for(title=title, document_date=START.date(), style=FileDateStyle.DASHES), page_count=1)
        for title in ("Invoice", "Letter")
    ]
    dialog = ExportDialog(
        reviews, tmp_path, open_after=False, style=FileDateStyle.DASHES, providers=[], preferred=AnalysisProvider.NONE, phone_photo_count=2
    )
    dialog.show()
    delete = next(switch for switch in dialog.findChildren(ToggleSwitch) if switch.text().startswith("Delete"))
    delete.setChecked(True)
    dialog.accept()
    assert dialog.delete_from_phone()
    assert [choice.file_name for choice in dialog.choices()] == ["2026-11-12 Invoice.pdf", "2026-11-12 Letter.pdf"]
    dialog.deleteLater()


def test_crop_step_is_reversible_and_stops_at_photo_boundary() -> None:
    session = _session("a", "b")
    session.resize_outline(0, inward=True)
    first, second = session.scan_pages()
    assert first.edit.quad.to_array().tolist() == [[0.25, 0.25], [99.75, 0.25], [99.75, 99.75], [0.25, 99.75]]
    assert second.edit.quad == Quad.full_image(SIDE, SIDE)
    session.resize_outline(0, inward=False)
    assert session.page(0).page.edit.quad == second.edit.quad
    session.resize_outline(0, inward=False)
    assert session.page(0).page.edit.quad == second.edit.quad
