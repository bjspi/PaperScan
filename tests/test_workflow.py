"""Behaviour: several photos become one PDF; the session keeps one shared filter."""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

import pymupdf
import pytest

from paperscan import pipeline
from paperscan.analysis.vision import AnalysisError
from paperscan.capture.photo_files import collect_photos
from paperscan.export.naming import FileDateStyle
from paperscan.imaging.filters import FilterMode, FilterSettings
from paperscan.pipeline import ExportCancelledError, open_page, prepare_documents, prepare_export, suggested_choice, write_export
from paperscan.session import DocumentSession, load_session_page
from paperscan.settings import AppSettings


def test_batch_preserves_pages_progress_and_existing_files(document_photo_file: Path, offline_settings: AppSettings) -> None:
    page = open_page(document_photo_file, offline_settings)
    progress = []
    drafts = prepare_documents([[page, page], [page]], offline_settings, lambda _, fraction: progress.append(fraction))
    assert progress == sorted(progress)
    assert (progress[0], progress[-1]) == (0, 1)
    output = Path(offline_settings.output_dir)
    targets = [write_export(draft, suggested_choice(draft, FileDateStyle.DOTS), output) for draft in drafts]
    assert targets[0].name == f"{page.captured_at:%Y.%m.%d} Scan.pdf"
    assert targets[1].name == f"{targets[0].stem} (2).pdf"
    for target, expected_pages in zip(targets, (2, 1), strict=True):
        with pymupdf.open(target) as document:
            assert document.page_count == expected_pages


def test_cancel_does_not_wait_for_analysis(
    document_photo_file: Path, offline_settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cancel = threading.Event()
    release = threading.Event()

    def slow_analysis(*_args):
        cancel.set()
        release.wait(timeout=5)
        raise AssertionError("Export waited for the analysis")

    monkeypatch.setattr(pipeline, "analyze_document", slow_analysis)
    try:
        with pytest.raises(ExportCancelledError):
            prepare_export([open_page(document_photo_file, offline_settings)], offline_settings, cancel=cancel)
    finally:
        release.set()


def test_session_shared_and_page_filters(document_photo_file: Path, offline_settings: AppSettings) -> None:
    session = DocumentSession(FilterSettings())
    page = load_session_page(document_photo_file, offline_settings)
    for _ in range(3):
        session.add(page)
    clear = FilterSettings(mode=FilterMode.CLEAR)
    session.set_filter(0, clear, only_this_page=False)
    assert {entry.page.edit.filter.mode for entry in session.pages} == {FilterMode.CLEAR}
    session.set_filter(1, FilterSettings(mode=FilterMode.PHOTO), only_this_page=True)
    session.set_filter(0, FilterSettings(mode=FilterMode.BLACK_WHITE), only_this_page=False)
    assert [entry.page.edit.filter.mode for entry in session.pages] == [FilterMode.BLACK_WHITE, FilterMode.PHOTO, FilterMode.BLACK_WHITE]


def test_failing_ai_keeps_the_finished_pages(
    document_photo_file: Path, offline_settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline(*_args):
        raise AnalysisError("no network")

    monkeypatch.setattr(pipeline, "analyze_document", offline)
    draft = prepare_export([open_page(document_photo_file, offline_settings)], offline_settings)
    assert len(draft.pages) == 1
    assert draft.analysis_error == "no network"
    assert suggested_choice(draft, FileDateStyle.DOTS).title == "Scan"


def test_picked_files_and_folders_are_sorted_by_capture_time(document_photo_file: Path, tmp_path: Path) -> None:
    folder = tmp_path / "more"
    folder.mkdir()
    (folder / "notes.txt").write_text("not a photo")
    for name, taken in (("b.jpg", 200), ("a.jpg", 100)):
        shutil.copyfile(document_photo_file, folder / name)
        os.utime(folder / name, (taken, taken))
    assert [path.name for path in collect_photos([document_photo_file, folder])] == ["a.jpg", "b.jpg", "photo.jpg"]
