# Modified for the Windows 11 fork to share overlap checks with window filtering.
import threading
import time
from dataclasses import dataclass

from dexter_client import Adapter
from vla_client.screen import Desktop, MouseCommand, ScreenPoint, WindowInfo
from vla_client.session import PointerEnd
from vla_protocol import Rect


def contains(rect: Rect, point: ScreenPoint) -> bool:
    return rect.x <= point.x < rect.x + rect.w and rect.y <= point.y < rect.y + rect.h


def intersection(first: Rect, second: Rect) -> Rect:
    area = shared_area(first, second)
    if area is None:
        raise ValueError("the selected window and area do not overlap")
    return area


def shared_area(first: Rect, second: Rect) -> Rect | None:
    x = max(first.x, second.x)
    y = max(first.y, second.y)
    w = min(first.x + first.w, second.x + second.w) - x
    h = min(first.y + first.h, second.y + second.h) - y
    if w <= 0 or h <= 0:
        return None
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
    def __init__(self, stopped: threading.Event, idle_s: float, area: Rect):
        self.stopped = stopped
        self.idle_s = idle_s
        self.deadline: float | None = None
        self.area = area
        self.presses: list[str] = []
        self.scroll = 0
        self.scrolled = False
        self.left = False
        self.right = False
        self.expired = False

    def answered(self) -> None:
        if self.deadline is None:
            self.deadline = time.monotonic() + self.idle_s

    def idle_deadline(self) -> float | None:
        if self.presses or self.scrolled:
            return None
        return self.deadline

    def is_set(self) -> bool:
        if self.stopped.is_set():
            return True
        deadline = self.idle_deadline()
        if deadline is not None and time.monotonic() >= deadline:
            self.expired = True
        return self.expired

    def wait(self, timeout: float) -> bool:
        deadline = self.idle_deadline()
        if deadline is not None:
            timeout = min(timeout, max(0.0, deadline - time.monotonic()))
        return self.stopped.wait(timeout) or self.is_set()

    def check(self, command: MouseCommand) -> None:
        pressing = command.left_down or command.right_down or command.scroll_ticks
        if pressing and not contains(self.area, command.position):
            raise ValueError("Dexter pressed outside the selected area")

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
    def __init__(self, desktop: Desktop):
        self.source = desktop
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
        attempt.answered()
        if attempt.is_set():
            return
        attempt.check(command)
        if attempt.is_set():
            return
        self.source.apply(command)
        attempt.record(command)


class PointerAdapter:
    def __init__(self, adapter: Adapter):
        self.name = adapter.name
        self.source = adapter

    def capture(self):
        return self.source.capture()

    def watch_mouse(self, callback, on_failure):
        return self.source.watch_mouse(callback, on_failure)

    def screen_lock(self):
        return self.source.screen_lock()

    def permissions(self):
        return self.source.permissions()

    def desktop(self) -> PointerDesktop:
        return PointerDesktop(self.source.desktop())
