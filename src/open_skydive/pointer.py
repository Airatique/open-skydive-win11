import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from dexter_client import Adapter
from vla_client.screen import Desktop, MouseCommand, ScreenPoint, WindowInfo
from vla_client.session import PointerEnd
from vla_protocol import Rect

WindowAt = Callable[[ScreenPoint], int | None]


def contains(rect: Rect, point: ScreenPoint) -> bool:
    return rect.x <= point.x < rect.x + rect.w and rect.y <= point.y < rect.y + rect.h


def intersection(first: Rect, second: Rect) -> Rect:
    x = max(first.x, second.x)
    y = max(first.y, second.y)
    w = min(first.x + first.w, second.x + second.w) - x
    h = min(first.y + first.h, second.y + second.h) - y
    if w <= 0 or h <= 0:
        raise ValueError("the selected window and area do not overlap")
    return Rect(x, y, w, h)


def window_rect(windows: tuple[WindowInfo, ...], number: int) -> Rect:
    for window in windows:
        if window.id == number:
            return window.rect
    raise ValueError(f"window {number} is no longer visible")


@dataclass(frozen=True)
class PointerResult(PointerEnd):
    details: str


class Attempt:
    def __init__(self, stopped: threading.Event, idle_s: float, area: Rect, window: int | None):
        self.stopped = stopped
        self.deadline = time.monotonic() + idle_s
        self.area = area
        self.window = window
        self.presses: list[str] = []
        self.scroll = 0
        self.scrolled = False
        self.left = False
        self.right = False
        self.expired = False

    def is_set(self) -> bool:
        if self.stopped.is_set():
            return True
        if not self.presses and not self.scrolled and time.monotonic() >= self.deadline:
            self.expired = True
        return self.expired

    def wait(self, timeout: float) -> bool:
        if not self.presses and not self.scrolled:
            timeout = min(timeout, max(0.0, self.deadline - time.monotonic()))
        return self.stopped.wait(timeout) or self.is_set()

    def check(self, command: MouseCommand, window_at: WindowAt) -> None:
        if not contains(self.area, command.position):
            raise ValueError("Dexter left the selected area")
        if self.window is None:
            return
        if command.left_down or command.right_down or command.scroll_ticks:
            if window_at(command.position) != self.window:
                raise ValueError(f"the target is outside window {self.window} or covered")

    def record(self, command: MouseCommand) -> None:
        point = command.position
        if command.left_down and not self.left:
            self.presses.append(f"left press at ({point.x}, {point.y})")
        if command.right_down and not self.right:
            self.presses.append(f"right press at ({point.x}, {point.y})")
        self.left = command.left_down
        self.right = command.right_down
        if command.scroll_ticks:
            self.scrolled = True
            self.scroll += command.scroll_ticks

    def details(self) -> str:
        parts = list(self.presses)
        if self.scrolled:
            direction = "down" if self.scroll < 0 else "up"
            parts.append(f"scrolled {direction} {abs(self.scroll)} ticks net")
        return ", ".join(parts)


class PointerDesktop:
    def __init__(self, desktop: Desktop, window_at: WindowAt):
        self.source = desktop
        self.window_at = window_at
        self.attempt: Attempt | None = None

    def display_rects(self):
        return self.source.display_rects()

    def list_windows(self):
        return self.source.list_windows()

    def position(self):
        return self.source.position()

    def move(self, to, stopped):
        return self.source.move(to, stopped)

    def click(self, at, button, count, stopped):
        return self.source.click(at, button, count, stopped)

    def drag(self, start, end, stopped):
        return self.source.drag(start, end, stopped)

    def release_all(self):
        return self.source.release_all()

    def type_text(self, text, stopped):
        return self.source.type_text(text, stopped)

    def press_keys(self, keys, stopped):
        return self.source.press_keys(keys, stopped)

    def apply(self, command: MouseCommand) -> None:
        attempt = self.attempt
        if attempt is None:
            self.source.apply(command)
            return
        if attempt.is_set():
            return
        attempt.check(command, self.window_at)
        if attempt.is_set():
            return
        self.source.apply(command)
        attempt.record(command)


class PointerAdapter:
    def __init__(self, adapter: Adapter, window_at: WindowAt):
        self.name = adapter.name
        self.source = adapter
        self.window_at = window_at

    def capture(self):
        return self.source.capture()

    def watch_mouse(self, callback, on_failure):
        return self.source.watch_mouse(callback, on_failure)

    def screen_lock(self):
        return self.source.screen_lock()

    def permissions(self):
        return self.source.permissions()

    def desktop(self) -> PointerDesktop:
        return PointerDesktop(self.source.desktop(), self.window_at)
