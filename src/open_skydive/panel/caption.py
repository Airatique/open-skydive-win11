from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QPoint, QRect, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow

QML_DIRECTORY = Path(__file__).resolve().parent
CURSOR_OFFSET = 22
SCREEN_MARGIN = 8


def place_caption(point: QPoint, width: int, height: int, screen: QRect) -> QPoint:
    x = point.x() + CURSOR_OFFSET
    if x + width > screen.right() - SCREEN_MARGIN:
        x = point.x() - CURSOR_OFFSET - width
    y = point.y() + CURSOR_OFFSET
    if y + height > screen.bottom() - SCREEN_MARGIN:
        y = point.y() - CURSOR_OFFSET - height
    x = max(screen.left() + SCREEN_MARGIN, min(x, screen.right() - SCREEN_MARGIN - width))
    y = max(screen.top() + SCREEN_MARGIN, min(y, screen.bottom() - SCREEN_MARGIN - height))
    return QPoint(x, y)


class Caption(QObject):
    def __init__(self) -> None:
        super().__init__()
        engine = QQmlEngine(self)
        component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML_DIRECTORY / "Caption.qml")))
        window = component.create()
        if not isinstance(window, QQuickWindow):
            raise RuntimeError(f"Caption.qml failed to load: {component.errorString()}")
        QObject.setParent(window, self)
        QObject.setParent(engine, None)
        QObject.setParent(engine, self)
        self._engine: QQmlEngine | None = engine
        self._window = window

    @property
    def window(self) -> QQuickWindow:
        return self._window

    def show(self, text: str, x: float, y: float) -> None:
        if not text:
            raise ValueError("caption text must not be empty")
        point = QPoint(round(x), round(y))
        screen = QGuiApplication.screenAt(point)
        if screen is None:
            raise ValueError(f"point {point.x()},{point.y()} is on no screen")
        self._window.setProperty("text", text)
        self._window.setProperty("shown", True)
        position = place_caption(
            point, self._window.width(), self._window.height(), screen.geometry()
        )
        self._window.setScreen(screen)
        self._window.setPosition(position)

    def clear(self) -> None:
        self._window.setProperty("shown", False)
        self._window.setProperty("text", "")

    def close(self) -> None:
        if self._engine is None:
            return
        self._window.hide()
        shiboken6.delete(self._window)
        shiboken6.delete(self._engine)
        self._engine = None
