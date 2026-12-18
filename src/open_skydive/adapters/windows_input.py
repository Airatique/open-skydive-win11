"""Windows 11 hotkeys and physical mouse routing for the click-through Qt panel."""

import ctypes
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from ctypes import wintypes

from dexter_adapter_windows import win32
from dexter_adapter_windows.config import INJECTED_MARKER, START_TIMEOUT_S, STOP_JOIN_S

from open_skydive.adapters.panel_mouse import (
    ClickRouter,
    MouseButton,
    MouseInput,
    MouseKind,
    PanelShape,
    Route,
    ShapeBoard,
)

WH_KEYBOARD_LL = 13
LLKHF_INJECTED = 0x10
LLKHF_UP = 0x80
LLMHF_INJECTED = 0x01
VK_ESCAPE = 0x1B
VK_F1 = 0x70
MODIFIERS = frozenset({0x5B, 0x5C, *range(0xA0, 0xA6)})
STOP_WINDOW_S = 1.0
SHORTCUTS = {
    "shift_l": 0xA0,
    "shift_r": 0xA1,
    "ctrl_l": 0xA2,
    "ctrl_r": 0xA3,
    "alt_l": 0xA4,
    "alt_r": 0xA5,
    **{f"f{n}": VK_F1 + n - 1 for n in range(1, 25)},
}
WM_MOUSEMOVE = 0x0200
MOUSE_KINDS = {
    WM_MOUSEMOVE: (MouseKind.MOVE, None),
    0x0201: (MouseKind.PRESS, MouseButton.LEFT),
    0x0202: (MouseKind.RELEASE, MouseButton.LEFT),
    0x0204: (MouseKind.PRESS, MouseButton.RIGHT),
    0x0205: (MouseKind.RELEASE, MouseButton.RIGHT),
}


class KeyboardEvent(ctypes.Structure):
    _fields_ = (
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", win32.ULONG_PTR),
    )


def parse_shortcut(shortcut: str) -> int:
    key = shortcut.strip().lower()
    if key.startswith("<") and key.endswith(">"):
        key = key[1:-1]
    if key not in SHORTCUTS:
        raise ValueError(f"Unknown Windows shortcut {shortcut!r}. Try alt_r or F8.")
    return SHORTCUTS[key]


class Shortcuts:
    """Track shortcut state only. Never collect text or swallow keystrokes."""

    def __init__(
        self,
        key: int,
        toggle: Callable[[], None],
        stop: Callable[[], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.key = key
        self.toggle = toggle
        self.stop = stop
        self.clock = clock
        self.down = False
        self.armed = False
        self.modifiers: set[int] = set()
        self.escape_down = False
        self.first_escape: float | None = None

    def handle(self, event: KeyboardEvent) -> None:
        if event.flags & LLKHF_INJECTED or event.dwExtraInfo == INJECTED_MARKER:
            return
        down = not event.flags & LLKHF_UP
        if event.vkCode == self.key:
            if down and not self.down:
                self.armed = not self.modifiers
            self.down = down
            if not down and self.armed:
                self.armed = False
                self.toggle()
            return
        if down:
            self.armed = False
        if event.vkCode in MODIFIERS:
            if down:
                self.modifiers.add(event.vkCode)
            else:
                self.modifiers.discard(event.vkCode)
        if event.vkCode == VK_ESCAPE:
            if down and not self.escape_down:
                now = self.clock()
                if self.first_escape is not None and now - self.first_escape <= STOP_WINDOW_S:
                    self.first_escape = None
                    self.stop()
                else:
                    self.first_escape = now
            self.escape_down = down


def mouse_input(
    message: int, event: win32.MSLLHOOKSTRUCT, shape: PanelShape, *, dragging: bool
) -> MouseInput:
    kind, button = MOUSE_KINDS[message]
    if dragging and kind is MouseKind.MOVE:
        kind = MouseKind.DRAG
    # Win32 uses physical coordinates. Qt scales within each display, not its origin.
    x, y = shape.screen_origin
    return MouseInput(
        kind,
        x + (event.pt.x - x) / shape.pixel_ratio,
        y + (event.pt.y - y) / shape.pixel_ratio,
        from_this_app=bool(event.flags & LLMHF_INJECTED) or event.dwExtraInfo == INJECTED_MARKER,
        button=button,
    )


class WindowsTap:
    """Keep the Windows hook pump separate from Qt and all agent work."""

    def __init__(
        self,
        board: ShapeBoard,
        deliver: Callable[[MouseInput, Route], None],
        on_failure: Callable[[Exception], None],
        keys: Shortcuts,
    ) -> None:
        self.board = board
        self.deliver = deliver
        self.on_failure = on_failure
        self.keys = keys
        self.router = ClickRouter()
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name="windows-shortcuts", daemon=True)
        self.thread_id: int | None = None
        self.error: Exception | None = None

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(START_TIMEOUT_S):
            self.stop()
            raise RuntimeError("Windows input monitoring timed out.")
        if self.error is not None:
            raise RuntimeError(f"Windows input monitoring failed: {self.error}") from self.error

    def run(self) -> None:
        user = win32.user32
        message = wintypes.MSG()
        try:
            # Create the thread's queue before close() can send it WM_QUIT.
            user.PeekMessageW(ctypes.byref(message), None, 0, 0, win32.PM_NOREMOVE)
            self.thread_id = win32.kernel32.GetCurrentThreadId()
            module = win32.kernel32.GetModuleHandleW(None)
            # Strongly reference both native callbacks until both hooks are removed.
            callbacks = {
                WH_KEYBOARD_LL: win32.HOOKPROC(self.keyboard),
                win32.WH_MOUSE_LL: win32.HOOKPROC(self.mouse),
            }
            with ExitStack() as stack:
                for kind, callback in callbacks.items():
                    handle = user.SetWindowsHookExW(kind, callback, module, 0)
                    if not handle:
                        raise win32.last_error("SetWindowsHookExW")
                    stack.callback(user.UnhookWindowsHookEx, handle)
                self.ready.set()
                while not self.stopped.is_set():
                    result = user.GetMessageW(ctypes.byref(message), None, 0, 0)
                    if result < 0:
                        raise win32.last_error("GetMessageW")
                    if not result and not self.stopped.is_set():
                        raise RuntimeError("The Windows input monitor exited unexpectedly.")
        except Exception as error:  # noqa: BLE001 - hand off thread failures to Qt
            self.fail(error)
        finally:
            self.thread_id = None
            self.ready.set()

    def fail(self, error: Exception) -> None:
        if not self.stopped.is_set():
            self.error = error
            self.stopped.set()
            if self.ready.is_set():
                self.on_failure(error)
                win32.user32.PostThreadMessageW(self.thread_id, win32.WM_QUIT, 0, 0)

    def keyboard(self, code: int, message: int, data: int) -> int:
        try:
            if code == win32.HC_ACTION and not self.stopped.is_set():
                self.keys.handle(KeyboardEvent.from_address(data))
        except Exception as error:  # noqa: BLE001 - no exceptions across ctypes
            self.fail(error)
        return win32.user32.CallNextHookEx(None, code, message, data)

    def mouse(self, code: int, message: int, data: int) -> int:
        try:
            if code == win32.HC_ACTION and message in MOUSE_KINDS and not self.stopped.is_set():
                shape = self.board.current()
                event = mouse_input(
                    message,
                    win32.MSLLHOOKSTRUCT.from_address(data),
                    shape,
                    dragging=self.router.gesture,
                )
                route = self.router.route(event, shape)
                if route is not Route.PASS:
                    self.deliver(event, route)
                if route is Route.TAKE:
                    return 1
        except Exception as error:  # noqa: BLE001 - pass input through on failure
            self.fail(error)
        return win32.user32.CallNextHookEx(None, code, message, data)

    def stop(self) -> None:
        self.stopped.set()
        thread_id = self.thread_id
        if thread_id is not None:
            win32.user32.PostThreadMessageW(thread_id, win32.WM_QUIT, 0, 0)
        if self.thread.is_alive():
            self.thread.join(STOP_JOIN_S)
            if self.thread.is_alive():
                raise RuntimeError("Windows input monitoring did not stop in time.")
