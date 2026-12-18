"""Windows 11 platform tests. All native input hooks and foreground APIs are mocked."""

import ctypes
import os
import sys
import threading
from unittest.mock import Mock, call

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform != "win32":
    pytest.skip("Windows SDK bindings", allow_module_level=True)

from dexter_adapter_windows import win32
from dexter_adapter_windows.config import INJECTED_MARKER
from PySide6.QtCore import QEvent, QRectF, Qt

from open_skydive.adapters.panel_mouse import MouseKind, PanelShape, Route, ShapeBoard
from open_skydive.adapters.windows import (
    CLICK_THROUGH,
    WDA_EXCLUDEFROMCAPTURE,
    FocusError,
    InputMonitoringMissing,
    Target,
    Windows,
    protect_overlay,
)
from open_skydive.adapters.windows_input import (
    LLKHF_INJECTED,
    LLKHF_UP,
    LLMHF_INJECTED,
    VK_ESCAPE,
    KeyboardEvent,
    Shortcuts,
    WindowsTap,
    parse_shortcut,
)
from open_skydive.panel.caption import Caption
from open_skydive.panel.panel import Panel


@pytest.fixture
def native(monkeypatch):
    user = Mock()
    user.CallNextHookEx.return_value = 42
    user.IsWindowVisible.return_value = True
    user.IsIconic.return_value = False
    user.GetForegroundWindow.return_value = 100
    user.SetWindowDisplayAffinity.return_value = True
    user.GetWindowLongPtrW.return_value = CLICK_THROUGH
    user.SetWindowsHookExW.side_effect = [11, 12]
    finished = threading.Event()
    user.GetMessageW.side_effect = lambda *_: 0 if finished.wait(2) else -1
    user.PostThreadMessageW.side_effect = lambda *_: finished.set()

    def set_pid(handle, ptr):
        ptr._obj.value = os.getpid() if handle == 200 else 42
        return 1

    def get_affinity(_handle, ptr):
        ptr._obj.value = WDA_EXCLUDEFROMCAPTURE
        return True

    user.GetWindowDisplayAffinity.side_effect = get_affinity
    user.GetWindowThreadProcessId.side_effect = set_pid
    monkeypatch.setattr(win32, "user32", user)
    monkeypatch.setattr(win32, "kernel32", Mock(GetCurrentThreadId=Mock(return_value=123)))
    return user


@pytest.fixture
def keys():
    return Shortcuts(parse_shortcut("alt_r"), Mock(), Mock())


@pytest.mark.parametrize(("name", "code"), [("alt_r", 165), ("<F8>", 119), (" f24 ", 135)])
def test_shortcuts(name, code):
    assert parse_shortcut(name) == code


@pytest.mark.parametrize("name", ["esc", "f25", "a", "<alt_r", ""])
def test_invalid_shortcut(name):
    with pytest.raises(ValueError, match="F8"):
        parse_shortcut(name)


def test_repeats_chords_and_injected_events_do_not_toggle(keys):
    keys.handle(KeyboardEvent(keys.key, flags=LLKHF_INJECTED))
    keys.handle(KeyboardEvent(keys.key, dwExtraInfo=INJECTED_MARKER))
    keys.handle(KeyboardEvent(keys.key, flags=LLKHF_UP))
    keys.handle(KeyboardEvent(keys.key))
    keys.handle(KeyboardEvent(0x41))
    keys.handle(KeyboardEvent(keys.key))
    keys.handle(KeyboardEvent(keys.key, flags=LLKHF_UP))
    keys.handle(KeyboardEvent(parse_shortcut("shift_l")))
    keys.handle(KeyboardEvent(keys.key))
    keys.handle(KeyboardEvent(keys.key, flags=LLKHF_UP))
    keys.handle(KeyboardEvent(parse_shortcut("shift_l"), flags=LLKHF_UP))
    keys.toggle.assert_not_called()
    keys.handle(KeyboardEvent(keys.key))
    keys.handle(KeyboardEvent(keys.key))
    keys.handle(KeyboardEvent(keys.key, flags=LLKHF_UP))
    keys.handle(KeyboardEvent(keys.key, flags=LLKHF_UP))
    keys.toggle.assert_called_once_with()


def test_double_escape_requires_two_separate_physical_presses_in_one_second(keys):
    keys.clock = Mock(side_effect=[0.1, 1.2, 1.8])
    keys.handle(KeyboardEvent(VK_ESCAPE))
    keys.handle(KeyboardEvent(VK_ESCAPE))
    keys.handle(KeyboardEvent(VK_ESCAPE, flags=LLKHF_UP))
    keys.handle(KeyboardEvent(VK_ESCAPE, flags=LLKHF_INJECTED))
    keys.handle(KeyboardEvent(VK_ESCAPE))
    keys.handle(KeyboardEvent(VK_ESCAPE, flags=LLKHF_UP))
    keys.stop.assert_not_called()
    keys.handle(KeyboardEvent(VK_ESCAPE))
    keys.stop.assert_called_once_with()


def test_keyboard_hook_forwards_even_a_trigger_to_windows(native, keys):
    tap = WindowsTap(ShapeBoard(), Mock(), pytest.fail, keys)
    for flags in (0, LLKHF_UP):
        event = KeyboardEvent(keys.key, flags=flags)
        assert tap.keyboard(win32.HC_ACTION, 0, ctypes.addressof(event)) == 42
    keys.toggle.assert_called_once_with()
    assert native.CallNextHookEx.call_count == 2


def test_mouse_dpi_mapping_and_synthetic_click_through(native, keys):
    board = ShapeBoard()
    button = QRectF(-800, 45, 80, 60)
    board.publish(PanelShape(button, (button,), screen_origin=(-1000, 0), pixel_ratio=1.5))
    received = []
    tap = WindowsTap(board, lambda *pair: received.append(pair), pytest.fail, keys)
    event = win32.MSLLHOOKSTRUCT()
    event.pt.x, event.pt.y = -625, 90
    data = ctypes.addressof(event)
    event.flags = LLMHF_INJECTED
    assert tap.mouse(win32.HC_ACTION, 0x0201, data) == 42
    event.flags, event.dwExtraInfo = 0, INJECTED_MARKER
    assert tap.mouse(win32.HC_ACTION, 0x0201, data) == 42
    assert not received
    event.dwExtraInfo = 0
    assert tap.mouse(win32.HC_ACTION, 0x0201, data) == 1
    event.pt.x = -100
    assert tap.mouse(win32.HC_ACTION, 0x0200, data) == 1
    assert tap.mouse(win32.HC_ACTION, 0x0202, data) == 1
    press, route = received[0]
    assert (press.x, press.y, route) == (-750, 60, Route.TAKE)
    assert [item.kind for item, _ in received] == [
        MouseKind.PRESS,
        MouseKind.DRAG,
        MouseKind.RELEASE,
    ]
    assert native.CallNextHookEx.call_count == 2


def test_failed_second_hook_always_releases_first(native, keys):
    native.SetWindowsHookExW.side_effect = [11, 0]
    tap = WindowsTap(ShapeBoard(), Mock(), Mock(), keys)
    with pytest.raises(RuntimeError, match="SetWindowsHookExW"):
        tap.start()
    tap.stop()
    native.UnhookWindowsHookEx.assert_called_once_with(11)


def test_restore_refuses_stale_or_minimized_target_and_never_steals_focus(native):
    target = Target(100, 42)
    target.restore()
    with pytest.raises(FocusError, match="closed"):
        Target(100, 11).restore()
    native.IsIconic.return_value = True
    with pytest.raises(FocusError, match="minimized"):
        target.restore()
    native.IsIconic.return_value = False
    native.GetForegroundWindow.return_value = 300
    with pytest.raises(FocusError, match="Another window"):
        target.restore()
    native.SetForegroundWindow.assert_not_called()


def test_restoring_from_panel_checks_actual_foreground(native, qapp):
    integration = Windows()
    integration.remember_target()
    native.GetForegroundWindow.return_value = 200
    integration.remember_target()
    assert integration.target == Target(100, 42)
    with pytest.raises(FocusError, match="did not restore"):
        integration.restore_focus()
    native.GetForegroundWindow.side_effect = [200, 100]
    integration.restore_focus()
    native.SetForegroundWindow.assert_called_with(100)


def test_overlay_must_be_click_through(native):
    window = Mock()
    window.flags.return_value = Qt.WindowType.FramelessWindowHint
    with pytest.raises(InputMonitoringMissing, match="pass clicks"):
        protect_overlay(window)
    native.SetWindowDisplayAffinity.assert_not_called()


@pytest.fixture
def overlays(qapp):
    panel, caption = Panel(), Caption()
    panel.show()
    yield panel, caption
    panel.close()
    caption.close()
    qapp.processEvents()


@pytest.mark.parametrize(
    "api", ["GetWindowLongPtrW", "SetWindowDisplayAffinity", "GetWindowDisplayAffinity"]
)
def test_start_fails_closed_before_hooks_if_capture_exclusion_fails(native, overlays, api):
    panel, _ = overlays
    integration = Windows()
    setattr(native, api, Mock(return_value=0))
    with pytest.raises(InputMonitoringMissing, match="Tasks disabled"):
        integration.start("alt_r", Mock(), Mock(), panel.input_window, Mock())
    native.SetWindowsHookExW.assert_not_called()
    integration.close()


def test_start_protects_overlays_and_stop_releases_hooks(native, overlays, qapp):
    panel, caption = overlays
    integration = Windows()
    toggle, stop, failure = Mock(), Mock(), Mock()
    try:
        integration.start("F8", toggle, stop, panel.input_window, failure)
        for window in (panel.input_window, panel.notices_window, caption.window):
            native.SetWindowDisplayAffinity.assert_any_call(
                int(window.winId()), WDA_EXCLUDEFROMCAPTURE
            )
        integration.toggle_requested.emit()
        integration.stop_requested.emit()
        toggle.assert_not_called()
        qapp.processEvents()
        toggle.assert_called_once_with()
        stop.assert_called_once_with()
        native.SetWindowDisplayAffinity.return_value = False
        integration.eventFilter(panel.input_window, QEvent(QEvent.Type.Show))
        integration.eventFilter(panel.input_window, QEvent(QEvent.Type.Show))
        failure.assert_called_once()
        assert stop.call_count == 2
        with pytest.raises(FocusError):
            integration.restore_focus()
    finally:
        integration.close()
        integration.close()
    assert native.UnhookWindowsHookEx.call_args_list == [call(12), call(11)]


def test_mock_hook_forwards_panel_click_to_qt_and_remembers_new_target(native, overlays, qapp):
    panel, _ = overlays
    integration = Windows()
    toggled = Mock()
    panel.toggle_requested.connect(toggled)
    try:
        integration.start("F8", Mock(), Mock(), panel.input_window, Mock())
        native.GetForegroundWindow.return_value = 300
        hook = native.SetWindowsHookExW.call_args_list[1].args[1]
        shape = integration.panel_mouse.board.current()
        center = shape.clickable[0].center()
        x, y = shape.screen_origin
        event = win32.MSLLHOOKSTRUCT()
        event.pt.x = round(x + (center.x() - x) * shape.pixel_ratio)
        event.pt.y = round(y + (center.y() - y) * shape.pixel_ratio)
        for message in (0x0201, 0x0202):
            assert hook(win32.HC_ACTION, message, ctypes.addressof(event)) == 1
        qapp.processEvents()
        toggled.assert_called_once_with()
        assert integration.target == Target(300, 42)
    finally:
        integration.close()
