"""Regression checks for settings types and interactive preview updates."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsView, QToolButton

from paperscan.export.jpeg_encoding import ChromaSubsampling
from paperscan.gui.image_view import ImageView
from paperscan.gui.settings_window import SettingsWindow
from paperscan.settings import AppSettings, with_setting


def test_settings_window_preserves_jpeg_enum(qt_app: QApplication) -> None:
    settings = with_setting(AppSettings(), "jpeg.subsampling", ChromaSubsampling.QUARTER)
    window = SettingsWindow(settings)
    assert window.current_settings().jpeg.subsampling is ChromaSubsampling.QUARTER
    window.deleteLater()


def test_preview_keeps_inspection_area_across_filter_changes(qt_app: QApplication) -> None:
    preview = ImageView("Empty")
    preview.resize(400, 400)
    preview.show()
    preview.set_image(QPixmap(1600, 2000))
    qt_app.processEvents()
    canvas = preview.findChild(QGraphicsView)
    buttons = {button.text(): button for button in preview.findChildren(QToolButton)}
    buttons["100%"].click()
    assert canvas.transform().m11() * canvas.devicePixelRatioF() == 1
    viewport = canvas.viewport()
    center = viewport.rect().center()
    before = canvas.mapToScene(center)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseMove(viewport, center - QPoint(50, 50))
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=center - QPoint(50, 50))
    inspected = canvas.mapToScene(center)
    assert inspected.x() > before.x() and inspected.y() > before.y()
    preview.set_image(QPixmap(1600, 2000))
    assert canvas.mapToScene(center) == inspected
    buttons["Fit"].click()
    assert canvas.mapToScene(viewport.rect()).boundingRect().contains(canvas.sceneRect())
    preview.close()
