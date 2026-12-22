"""Filtered page preview with fit, pixel-for-pixel inspection and hand panning."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap, QResizeEvent, QTransform, QWheelEvent
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

MIN_VIEW_SIZE = 200
ZOOM_STEP = 1.25
MAX_ZOOM = 8.0
WHEEL_NOTCH = 120


class _Canvas(QGraphicsView):
    """Keep the same scene and scroll position across filter edits."""

    zoom_changed = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self._page = self.scene().addPixmap(QPixmap())
        self._page.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptDrops(False)  # dropped photos belong to the window, not to the scene
        self.viewport().setAcceptDrops(False)
        self.setMouseTracking(True)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setMinimumSize(MIN_VIEW_SIZE, MIN_VIEW_SIZE)
        self.setToolTip("Scroll to zoom. Drag to move the page.")
        self.fitted = True

    def show_image(self, image: QPixmap) -> None:
        """Update the image without resetting the inspected area."""
        previous = self.sceneRect()
        center = self.mapToScene(self.viewport().rect().center())
        self._page.setPixmap(image)
        self.setSceneRect(self._page.boundingRect())
        if image.isNull():
            self.fitted = True
        elif self.fitted:
            self.fit()
        elif previous != self.sceneRect() and not previous.isEmpty():
            self.centerOn(center.x() * image.width() / previous.width(), center.y() * image.height() / previous.height())

    def fit(self) -> None:
        """Keep the entire page visible on resize."""
        self.fitted = True
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self.zoom_changed.emit(self.zoom())

    def zoom(self) -> float:
        """Return physical screen pixels per image pixel, including display scaling."""
        return self.transform().m11() * self.devicePixelRatioF()

    def set_zoom(self, zoom: float) -> None:
        """Scale around the view's current anchor."""
        self.fitted = False
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        scale = zoom / self.devicePixelRatioF()
        self.setTransform(QTransform.fromScale(scale, scale))
        self.zoom_changed.emit(zoom)

    def zoom_by(self, steps: float) -> None:
        """Zoom in discrete or fractional wheel steps, stopping at fit or 100% on the way out."""
        bounds = self.sceneRect()
        fit = min(self.viewport().width() / bounds.width(), self.viewport().height() / bounds.height()) * self.devicePixelRatioF()
        target = self.zoom() * ZOOM_STEP**steps
        if steps < 0 and target <= fit <= 1:
            self.fit()
        else:
            self.set_zoom(max(min(1.0, fit), min(MAX_ZOOM, target)))

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt API
        """Keep the point under the pointer in place while zooming."""
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.zoom_by(event.angleDelta().y() / WHEEL_NOTCH)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt API
        """Refit only in whole-page mode."""
        super().resizeEvent(event)
        if self.fitted and not self.sceneRect().isEmpty():
            self.fit()


class ImageView(QWidget):
    """Zoomable page with a compact toolbar above the preview."""

    def __init__(self, placeholder: str, parent: QWidget | None = None) -> None:
        """Show the placeholder until a rendered page is available."""
        super().__init__(parent)
        self._canvas = _Canvas()
        self._empty_text = placeholder
        self._placeholder = QLabel(placeholder)
        self._placeholder.setObjectName("canvas")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._placeholder.setMinimumSize(MIN_VIEW_SIZE, MIN_VIEW_SIZE)
        self._controls = QWidget()
        toolbar = QHBoxLayout(self._controls)
        toolbar.setContentsMargins(0, 4, 0, 4)
        toolbar.setSpacing(4)
        toolbar.addStretch()
        fit = _button("Fit", "Show the entire page")
        actual = _button("100%", "One screen pixel per output pixel")
        smaller = _button("−", "Zoom out")
        larger = _button("+", "Zoom in")
        fit.clicked.connect(self._canvas.fit)
        actual.clicked.connect(lambda: self._canvas.set_zoom(1.0))
        smaller.clicked.connect(lambda: self._canvas.zoom_by(-1))
        larger.clicked.connect(lambda: self._canvas.zoom_by(1))
        self._scale = QLabel()
        self._scale.setObjectName("hint")
        self._scale.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scale.setMinimumWidth(48)
        for widget in (fit, actual, smaller, self._scale, larger):
            toolbar.addWidget(widget)
        toolbar.addStretch()
        self._canvas.zoom_changed.connect(lambda value: self._scale.setText(f"{value:.0%}"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._controls)
        layout.addWidget(self._placeholder, 1)
        layout.addWidget(self._canvas, 1)
        self.clear_image()

    def rendering(self) -> None:
        """Distinguish a pending filter change from the finished image."""
        self._placeholder.setText("Rendering …")
        self._scale.setText("…")

    def set_image(self, pixmap: QPixmap) -> None:
        """Replace the image and enable inspection at output resolution."""
        self._placeholder.hide()
        self._canvas.show()
        self._canvas.show_image(pixmap)
        self._controls.setEnabled(True)
        self._scale.setText(f"{self._canvas.zoom():.0%}")

    def clear_image(self) -> None:
        """Clear the previous page and start the next one fitted."""
        self._canvas.hide()
        self._canvas.show_image(QPixmap())
        self._controls.setEnabled(False)
        self._scale.clear()
        self._placeholder.setText(self._empty_text)
        self._placeholder.show()


def _button(text: str, tooltip: str) -> QToolButton:
    button = QToolButton()
    button.setObjectName("pageAction")
    button.setText(text)
    button.setToolTip(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button
