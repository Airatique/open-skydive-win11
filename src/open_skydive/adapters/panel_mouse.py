# Windows 11 port: share Qt hit testing and event delivery without importing Quartz.
import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from functools import reduce
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSizeF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtQuick import QQuickItem, QQuickWindow

if sys.platform == "darwin":
    import Quartz as _Quartz

    Quartz: Any = _Quartz

logger = logging.getLogger(__name__)

FRAME_MS = 16
TAP_START_S = 2.0
TAP_STOP_S = 2.0
DOUBLE_CLICK = 2
CLICKABLE_ITEM_CLASSES = frozenset({"QQuickMouseArea", "QQuickTextInput"})


class MouseKind(Enum):
    MOVE = auto()
    PRESS = auto()
    DRAG = auto()
    RELEASE = auto()


class MouseButton(Enum):
    LEFT = Qt.MouseButton.LeftButton
    RIGHT = Qt.MouseButton.RightButton
    OTHER = Qt.MouseButton.MiddleButton


@dataclass(frozen=True)
class MouseInput:
    kind: MouseKind
    x: float
    y: float
    from_this_app: bool
    button: MouseButton | None = None
    clicks: int = 1
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier


class Route(Enum):
    PASS = auto()
    SHOW = auto()
    LEAVE = auto()
    TAKE = auto()


@dataclass(frozen=True)
class PanelShape:
    window: QRectF | None
    clickable: tuple[QRectF, ...]
    screen_origin: tuple[int, int] = (0, 0)
    pixel_ratio: float = 1.0

    def covers(self, x: float, y: float) -> bool:
        return self.window is not None and self.window.contains(QPointF(x, y))

    def clicks_at(self, x: float, y: float) -> bool:
        point = QPointF(x, y)
        return any(area.contains(point) for area in self.clickable)


HIDDEN_PANEL = PanelShape(None, ())


class ClickRouter:
    def __init__(self) -> None:
        self.gesture = False
        self.hovering = False

    def route(self, event: MouseInput, shape: PanelShape) -> Route:
        if event.from_this_app:
            return self.route_agent()
        if event.kind is MouseKind.MOVE:
            return self.route_move(event, shape)
        if event.kind is MouseKind.PRESS:
            self.gesture = self.gesture or shape.clicks_at(event.x, event.y)
            return Route.TAKE if self.gesture else Route.PASS
        if event.kind is MouseKind.DRAG:
            return Route.TAKE if self.gesture else Route.PASS
        taken, self.gesture = self.gesture, False
        return Route.TAKE if taken else Route.PASS

    def route_agent(self) -> Route:
        if not self.hovering:
            return Route.PASS
        self.hovering = False
        return Route.LEAVE

    def route_move(self, event: MouseInput, shape: PanelShape) -> Route:
        was_hovering, self.hovering = self.hovering, shape.covers(event.x, event.y)
        if self.hovering:
            return Route.SHOW
        return Route.LEAVE if was_hovering else Route.PASS


class ShapeBoard:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.shape = HIDDEN_PANEL

    def publish(self, shape: PanelShape) -> None:
        with self.lock:
            self.shape = shape

    def current(self) -> PanelShape:
        with self.lock:
            return self.shape


def read_panel_shape(window: QQuickWindow) -> PanelShape:
    if not window.isVisible():
        return HIDDEN_PANEL
    origin = QPointF(window.position())
    clickable = tuple(
        item.mapRectToScene(item.boundingRect()).translated(origin)
        for item in find_clickable_items(window.contentItem())
    )
    screen = window.screen().geometry()
    return PanelShape(
        QRectF(origin, QSizeF(window.size())),
        clickable,
        (screen.x(), screen.y()),
        window.devicePixelRatio(),
    )


def find_clickable_items(root: QQuickItem) -> list[QQuickItem]:
    found = []
    pending = [root]
    while pending:
        item = pending.pop()
        if not item.isVisible() or not item.isEnabled() or item.opacity() <= 0:
            continue
        if any(item.inherits(name) for name in CLICKABLE_ITEM_CLASSES):
            found.append(item)
        pending.extend(item.childItems())
    return found


if sys.platform == "darwin":
    TAP_DISABLED_EVENTS = (
        Quartz.kCGEventTapDisabledByTimeout,
        Quartz.kCGEventTapDisabledByUserInput,
    )
    MOUSE_KINDS = {
        Quartz.kCGEventMouseMoved: (MouseKind.MOVE, None),
        Quartz.kCGEventLeftMouseDown: (MouseKind.PRESS, MouseButton.LEFT),
        Quartz.kCGEventLeftMouseDragged: (MouseKind.DRAG, MouseButton.LEFT),
        Quartz.kCGEventLeftMouseUp: (MouseKind.RELEASE, MouseButton.LEFT),
        Quartz.kCGEventRightMouseDown: (MouseKind.PRESS, MouseButton.RIGHT),
        Quartz.kCGEventRightMouseDragged: (MouseKind.DRAG, MouseButton.RIGHT),
        Quartz.kCGEventRightMouseUp: (MouseKind.RELEASE, MouseButton.RIGHT),
        Quartz.kCGEventOtherMouseDown: (MouseKind.PRESS, MouseButton.OTHER),
        Quartz.kCGEventOtherMouseDragged: (MouseKind.DRAG, MouseButton.OTHER),
        Quartz.kCGEventOtherMouseUp: (MouseKind.RELEASE, MouseButton.OTHER),
    }
    MODIFIER_FLAGS = (
        (Quartz.kCGEventFlagMaskShift, Qt.KeyboardModifier.ShiftModifier),
        (Quartz.kCGEventFlagMaskCommand, Qt.KeyboardModifier.ControlModifier),
        (Quartz.kCGEventFlagMaskControl, Qt.KeyboardModifier.MetaModifier),
        (Quartz.kCGEventFlagMaskAlternate, Qt.KeyboardModifier.AltModifier),
    )


def read_mouse_input(event_type: int, event: Any, own_pid: int) -> MouseInput:
    kind, button = MOUSE_KINDS[event_type]
    location = Quartz.CGEventGetLocation(event)
    source_pid = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUnixProcessID)
    flags = Quartz.CGEventGetFlags(event)
    modifiers = Qt.KeyboardModifier.NoModifier
    for mask, modifier in MODIFIER_FLAGS:
        if flags & mask:
            modifiers |= modifier
    return MouseInput(
        kind,
        location.x,
        location.y,
        source_pid == own_pid,
        button,
        int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventClickState)),
        modifiers,
    )


class MouseTap:
    def __init__(
        self,
        own_pid: int,
        board: ShapeBoard,
        deliver: Callable[[MouseInput, Route], None],
        on_failure: Callable[[Exception], None],
    ) -> None:
        self.own_pid = own_pid
        self.board = board
        self.deliver = deliver
        self.on_failure = on_failure
        self.router = ClickRouter()
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.tap: Any = None
        self.loop: Any = None
        self.stopped = False
        self.failed = False
        self.thread = threading.Thread(target=self.run, name="panel-mouse", daemon=True)

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(TAP_START_S):
            raise RuntimeError(f"the panel mouse tap did not start within {TAP_START_S:g} s")
        if self.tap is None:
            raise RuntimeError(
                "macOS refused the event tap that gives the panel your clicks. "
                "Turn on Accessibility for this program in System Settings, Privacy and Security."
            )

    def run(self) -> None:
        mask = reduce(lambda bits, kind: bits | Quartz.CGEventMaskBit(kind), MOUSE_KINDS, 0)
        tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap,
            Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionDefault,
            mask,
            self.seen,
            None,
        )
        if tap is None:
            self.ready.set()
            return
        loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(
            loop, Quartz.CFMachPortCreateRunLoopSource(None, tap, 0), Quartz.kCFRunLoopCommonModes
        )
        Quartz.CGEventTapEnable(tap, True)
        with self.lock:
            self.tap, self.loop = tap, loop
            stopped = self.stopped
        self.ready.set()
        if stopped:
            close_tap(tap, loop)
            return
        try:
            Quartz.CFRunLoopRun()
        except Exception as error:  # noqa: BLE001
            self.fail(error)
            return
        self.fail(RuntimeError("the panel mouse tap run loop ended"))

    def seen(self, proxy: Any, event_type: int, event: Any, refcon: Any) -> Any:
        if event_type in TAP_DISABLED_EVENTS:
            logger.warning("macOS disabled the panel mouse tap, so it is enabled again")
            Quartz.CGEventTapEnable(self.tap, True)
            return event
        try:
            mouse = read_mouse_input(event_type, event, self.own_pid)
            route = self.router.route(mouse, self.board.current())
        except Exception as error:  # noqa: BLE001
            self.fail(error)
            return event
        if route is not Route.PASS:
            self.deliver(mouse, route)
        return None if route is Route.TAKE else event

    def fail(self, error: Exception) -> None:
        with self.lock:
            if self.stopped or self.failed:
                return
            self.failed = True
        self.on_failure(error)

    def stop(self) -> None:
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            tap, loop = self.tap, self.loop
        if tap is not None:
            close_tap(tap, loop)
        if self.thread.is_alive():
            self.thread.join(TAP_STOP_S)
            if self.thread.is_alive():
                raise RuntimeError(f"the panel mouse tap did not stop within {TAP_STOP_S:g} s")


def close_tap(tap: Any, loop: Any) -> None:
    Quartz.CGEventTapEnable(tap, False)
    Quartz.CFMachPortInvalidate(tap)
    Quartz.CFRunLoopStop(loop)


TapFactory = Callable[
    [int, ShapeBoard, Callable[[MouseInput, Route], None], Callable[[Exception], None]], Any
]


class PanelMouse(QObject):
    arrived = Signal(object, object)
    failed = Signal(str)

    def __init__(self, window: QQuickWindow, own_pid: int, make_tap: TapFactory = MouseTap) -> None:
        super().__init__()
        self.window = window
        self.board = ShapeBoard()
        self.held = Qt.MouseButton.NoButton
        self.arrived.connect(self.hand_over)
        self.timer = QTimer(self)
        self.timer.setInterval(FRAME_MS)
        self.timer.timeout.connect(self.publish_shape)
        self.tap = make_tap(own_pid, self.board, self.arrived.emit, self.report_failure)

    def start(self) -> None:
        self.publish_shape()
        self.timer.start()
        self.tap.start()

    def close(self) -> None:
        self.timer.stop()
        self.tap.stop()

    @Slot()
    def publish_shape(self) -> None:
        self.board.publish(read_panel_shape(self.window))

    def report_failure(self, error: Exception) -> None:
        logger.error("the panel mouse tap failed", exc_info=error)
        self.failed.emit(f"The panel stopped taking your clicks: {error}")

    @Slot(object, object)
    def hand_over(self, mouse: MouseInput, route: Route) -> None:
        if route is Route.LEAVE:
            QGuiApplication.sendEvent(self.window, QEvent(QEvent.Type.Leave))
            return
        if mouse.kind is MouseKind.PRESS and mouse.button is not None:
            self.held |= mouse.button.value
            self.send(QEvent.Type.MouseButtonPress, mouse)
            if mouse.clicks == DOUBLE_CLICK:
                self.send(QEvent.Type.MouseButtonDblClick, mouse)
        elif mouse.kind is MouseKind.RELEASE and mouse.button is not None:
            self.held &= ~mouse.button.value
            self.send(QEvent.Type.MouseButtonRelease, mouse)
        elif mouse.kind in (MouseKind.MOVE, MouseKind.DRAG):
            self.send(QEvent.Type.MouseMove, mouse)

    def send(self, kind: QEvent.Type, mouse: MouseInput) -> None:
        point = QPointF(mouse.x, mouse.y)
        button = Qt.MouseButton.NoButton
        if kind is not QEvent.Type.MouseMove and mouse.button is not None:
            button = mouse.button.value
        event = QMouseEvent(
            kind,
            point - QPointF(self.window.position()),
            point,
            button,
            self.held,
            mouse.modifiers,
        )
        QGuiApplication.sendEvent(self.window, event)
