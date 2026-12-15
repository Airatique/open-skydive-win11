from collections.abc import Sequence

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QTimer, Slot
from PySide6.QtGui import QCursor, QGuiApplication, QMouseEvent, QWindow

FRAME_MS = 16


class InactiveHover(QObject):
    def __init__(self, windows: Sequence[QWindow], parent: QObject) -> None:
        super().__init__(parent)
        self._windows = list(windows)
        self._last: dict[int, QPoint] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self.poll)
        self._timer.start()

    @Slot()
    def poll(self) -> None:
        if QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive:
            self._last.clear()
            return
        if QGuiApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        cursor = QCursor.pos()
        for index, window in enumerate(self._windows):
            inside = window.isVisible() and window.geometry().contains(cursor)
            if inside and self._last.get(index) != cursor:
                self._last[index] = cursor
                self._send_move(window, cursor)
            elif not inside and index in self._last:
                del self._last[index]
                QGuiApplication.sendEvent(window, QEvent(QEvent.Type.Leave))

    def _send_move(self, window: QWindow, cursor: QPoint) -> None:
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(window.mapFromGlobal(cursor)),
            QPointF(cursor),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QGuiApplication.sendEvent(window, event)
