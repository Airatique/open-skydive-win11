"""Windows 11 platform adapter for the OpenSkydive app and its Qt overlays."""

import ctypes
import os
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from dexter_adapter_windows import WindowsAdapter, win32
from dexter_adapter_windows.desktop import ensure_per_monitor_dpi
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QCursor, QGuiApplication, QPlatformSurfaceEvent, QWindow
from PySide6.QtQuick import QQuickWindow

from open_skydive.adapters.panel_mouse import MouseInput, MouseKind, PanelMouse, Route
from open_skydive.adapters.windows_input import Shortcuts, WindowsTap, parse_shortcut

WDA_EXCLUDEFROMCAPTURE = 0x11
WS_EX_TRANSPARENT = 0x20
WS_EX_LAYERED = 0x80000
CLICK_THROUGH = WS_EX_TRANSPARENT | WS_EX_LAYERED
win32.declare(win32.user32.GetForegroundWindow, wintypes.HWND)
win32.declare(win32.user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
win32.declare(
    win32.user32.SetWindowDisplayAffinity, wintypes.BOOL, wintypes.HWND, wintypes.DWORD
)
win32.declare(
    win32.user32.GetWindowDisplayAffinity,
    wintypes.BOOL,
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
)


class FocusError(RuntimeError):
    pass


class InputMonitoringMissing(RuntimeError):
    pass


def name_process(name: str) -> None:
    ensure_per_monitor_dpi()
    QCoreApplication.setApplicationName(name)


def protect_overlay(window: QQuickWindow) -> None:
    """Require click-through and Windows capture exclusion before enabling agent input."""
    if not window.flags() & Qt.WindowType.WindowTransparentForInput:
        raise InputMonitoringMissing("The OpenSkydive overlay must pass clicks through.")
    handle = int(window.winId())
    style = win32.user32.GetWindowLongPtrW(handle, win32.GWL_EXSTYLE)
    if style & CLICK_THROUGH != CLICK_THROUGH:
        raise InputMonitoringMissing("Windows did not enable click-through. Tasks disabled.")
    if not win32.user32.SetWindowDisplayAffinity(handle, WDA_EXCLUDEFROMCAPTURE):
        error = win32.last_error("SetWindowDisplayAffinity")
        raise InputMonitoringMissing(
            f"Windows could not exclude the overlay from screen capture. Tasks disabled. {error}"
        )
    affinity = wintypes.DWORD()
    if (
        not win32.user32.GetWindowDisplayAffinity(handle, ctypes.byref(affinity))
        or affinity.value != WDA_EXCLUDEFROMCAPTURE
    ):
        raise InputMonitoringMissing("Windows could not verify capture exclusion. Tasks disabled.")


def window_pid(handle: int) -> int:
    pid = wintypes.DWORD()
    win32.user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    return pid.value


@dataclass(frozen=True)
class Target:
    handle: int
    pid: int

    def restore(self) -> None:
        user = win32.user32
        if (
            window_pid(self.handle) != self.pid
            or not user.IsWindowVisible(self.handle)
            or user.IsIconic(self.handle)
        ):
            raise FocusError("The target window was closed, hidden or minimized.")
        front = user.GetForegroundWindow()
        if front == self.handle:
            return
        if front and window_pid(front) != os.getpid():
            raise FocusError("Another window took focus. Select the intended window and retry.")
        if not user.SetForegroundWindow(self.handle) or user.GetForegroundWindow() != self.handle:
            raise FocusError("Windows did not restore focus to the selected window.")


class WindowsPanelMouse(PanelMouse):
    def __init__(self, window, make_tap, remember_target: Callable[[], None]) -> None:
        super().__init__(window, os.getpid(), make_tap)
        self.remember_target = remember_target

    @Slot(object, object)
    def hand_over(self, mouse: MouseInput, route: Route) -> None:
        if route is Route.TAKE and mouse.kind is MouseKind.PRESS:
            self.remember_target()
        super().hand_over(mouse, route)


class Windows(QObject):
    toggle_requested = Signal()
    stop_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.adapter = WindowsAdapter()
        self.target: Target | None = None
        self.panel_mouse: WindowsPanelMouse | None = None
        self.closed = False
        self.failed = False
        self.toggle_requested.connect(self._toggle, Qt.ConnectionType.QueuedConnection)
        self.stop_requested.connect(self._stop, Qt.ConnectionType.QueuedConnection)

    def place(self, panel: QWindow, notices: QWindow) -> None:
        area = QGuiApplication.primaryScreen().availableGeometry()
        panel.setPosition(area.x() + (area.width() - panel.width()) // 2, area.y())
        notices.setPosition(area.x() + area.width() - notices.width(), area.y())

    def request_permissions(self) -> list[str]:
        with self.adapter.permissions() as permissions:
            return [permission.value for permission in permissions.missing()]

    def start(
        self,
        shortcut: str,
        toggle: Callable[[], None],
        stop: Callable[[], None],
        panel: QQuickWindow,
        panel_mouse_failed: Callable[[str], None],
    ) -> None:
        if self.closed or self.panel_mouse is not None:
            raise RuntimeError("The Windows integration can only start once.")
        keys = Shortcuts(
            parse_shortcut(shortcut), self.toggle_requested.emit, self.stop_requested.emit
        )
        self._toggle_callback = toggle
        self._stop_callback = stop
        self._failure_callback = panel_mouse_failed
        self.remember_target()
        # Include the caption even before its first show. Tray menus are not QQuickWindows.
        windows = [w for w in QGuiApplication.allWindows() if isinstance(w, QQuickWindow)]
        if panel not in windows:
            windows.append(panel)
        for window in windows:
            protect_overlay(window)
        for window in windows:
            window.installEventFilter(self)

        def make_tap(_pid, board, deliver, on_failure):
            return WindowsTap(board, deliver, on_failure, keys)

        self.panel_mouse = WindowsPanelMouse(panel, make_tap, self.remember_target)
        self.panel_mouse.failed.connect(self._fail)
        try:
            self.panel_mouse.start()
        except (RuntimeError, OSError) as error:
            self.close()
            raise InputMonitoringMissing(str(error)) from error

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Qt can recreate a native handle after a flag change or display reconfiguration.
        if self.closed or self.failed or not isinstance(watched, QQuickWindow):
            return False
        if event.type() == QEvent.Type.Show or (
            isinstance(event, QPlatformSurfaceEvent)
            and event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceEventType.SurfaceCreated
        ):
            try:
                protect_overlay(watched)
            except InputMonitoringMissing as error:
                self._fail(str(error))
        return False

    @Slot(str)
    def _fail(self, text: str) -> None:
        if not self.closed and not self.failed:
            self.failed = True
            self._failure_callback(text)
            self._stop_callback()

    @Slot()
    def _toggle(self) -> None:
        if not self.closed and not self.failed:
            self.remember_target()
            self._toggle_callback()

    @Slot()
    def _stop(self) -> None:
        if not self.closed:
            self._stop_callback()

    def remember_target(self) -> None:
        handle = win32.user32.GetForegroundWindow()
        if handle:
            pid = window_pid(handle)
            if pid and pid != os.getpid():
                self.target = Target(handle, pid)

    def restore_focus(self) -> None:
        if not QThread.isMainThread():
            raise RuntimeError("Window focus must be restored on the Qt main thread.")
        if self.closed or self.failed:
            raise FocusError("Windows input monitoring is unavailable.")
        if self.target is None:
            self.remember_target()
        if self.target is None:
            raise FocusError("Select an application window before using the panel.")
        self.target.restore()

    def cursor(self) -> tuple[float, float]:
        point = QCursor.pos()
        return point.x(), point.y()

    def close(self) -> None:
        self.closed = True
        if self.panel_mouse is not None:
            self.panel_mouse.close()
            self.panel_mouse = None
