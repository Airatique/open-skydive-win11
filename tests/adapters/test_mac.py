import threading
from contextlib import contextmanager
from dataclasses import dataclass, field

import pytest
from dexter_adapter_mac import MacAdapter
from dexter_client.errors import PermissionMissing
from dexter_client.permissions import Permission
from pynput.keyboard import Key, KeyCode
from PySide6.QtCore import QThread
from PySide6.QtGui import QGuiApplication, QWindow

import open_skydive.adapters.mac as mac_module
from open_skydive.adapters.mac import FocusError, InputMonitoringMissing, Mac

OWN_PID = 1
TARGET_PID = 500


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeListener:
    def __init__(self, on_press, on_release):
        self.on_press = on_press
        self.on_release = on_release
        self.started = False
        self.stopped = False
        self.alive = True
        self.waited = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def wait(self):
        self.waited = True

    def join(self, timeout):
        self.joined = timeout

    def is_alive(self):
        return self.alive

    def press(self, key):
        self.on_press(key)

    def release(self, key):
        self.on_release(key)

    def tap(self, key):
        self.press(key)
        self.release(key)


@dataclass
class FakeApplication:
    pid: int

    def processIdentifier(self):
        return self.pid


@dataclass
class FakeWorkspace:
    front: FakeApplication | None = field(default_factory=lambda: FakeApplication(TARGET_PID))
    activated: list[FakeApplication] = field(default_factory=list)
    refuses: bool = False
    observers: dict = field(default_factory=dict)

    def frontmost(self):
        return self.front

    def activate(self, application):
        if self.refuses:
            return False
        self.activated.append(application)
        self.front = application
        return True

    def observe_activations(self, callback):
        token = object()
        self.observers[token] = callback
        return token

    def stop_observing(self, token):
        del self.observers[token]

    def switch_to(self, application):
        self.front = application
        for callback in list(self.observers.values()):
            callback(application)


class FakeInputMonitoring:
    def __init__(self, granted=True):
        self.allowed = granted
        self.requests = 0

    def granted(self):
        return self.allowed

    def request(self):
        self.requests += 1


class FakePermissions:
    def __init__(self, missing):
        self.absent = missing
        self.requested = []

    def missing(self):
        return self.absent

    def request(self, permission):
        self.requested.append(permission)


class FakeAdapter:
    def __init__(self, missing=()):
        self.permission_checks = FakePermissions(list(missing))

    @contextmanager
    def permissions(self):
        yield self.permission_checks


class FakeFailedSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)


class FakePanelMouse:
    def __init__(self, window, own_pid):
        self.window = window
        self.own_pid = own_pid
        self.failed = FakeFailedSignal()
        self.started = False
        self.closed = 0

    def start(self):
        self.started = True

    def close(self):
        self.closed += 1


class Rig:
    def __init__(self, missing=(), monitoring=True, listener_alive=True):
        self.panel_mice = []
        self.panel_window = object()
        self.mouse_failures = []
        self.listener_alive = listener_alive
        self.input_monitoring = FakeInputMonitoring(monitoring)
        self.clock = FakeClock()
        self.workspace = FakeWorkspace()
        self.listeners = []
        self.calls = []
        self.mac = Mac(
            adapter=FakeAdapter(missing),
            listener_factory=self.make_listener,
            clock=self.clock,
            workspace=self.workspace,
            input_monitoring=self.input_monitoring,
            own_pid=OWN_PID,
            panel_mouse_factory=self.make_panel_mouse,
        )

    def make_panel_mouse(self, window, own_pid):
        made = FakePanelMouse(window, own_pid)
        self.panel_mice.append(made)
        return made

    def make_listener(self, on_press, on_release):
        listener = FakeListener(on_press, on_release)
        listener.alive = self.listener_alive
        self.listeners.append(listener)
        return listener

    def start(self, shortcut="alt_r"):
        self.mac.start(
            shortcut,
            lambda: self.calls.append("toggle"),
            lambda: self.calls.append("stop"),
            self.panel_window,
            self.mouse_failures.append,
        )
        return self.listeners[-1]


@pytest.fixture
def rig(qapp):
    made = Rig()
    yield made
    made.mac.close()


def test_the_production_mac_exposes_a_dexter_mac_adapter(qapp):
    assert isinstance(Mac().adapter, MacAdapter)


def test_the_production_mac_hides_its_own_windows_from_dexter(qapp):
    assert Mac(own_pid=4242).adapter.hidden_app_pid == 4242


def test_start_routes_the_user_mouse_to_the_panel_and_close_stops_it(rig):
    rig.start()

    (panel_mouse,) = rig.panel_mice
    assert (panel_mouse.window, panel_mouse.own_pid) == (rig.panel_window, OWN_PID)
    assert panel_mouse.started
    assert panel_mouse.failed.slots == [rig.mouse_failures.append]
    rig.mac.close()
    rig.mac.close()
    assert panel_mouse.closed == 1


def test_start_starts_the_listener(rig):
    listener = rig.start()

    assert listener.started


def test_start_twice_raises(rig):
    rig.start()

    with pytest.raises(RuntimeError, match="already started"):
        rig.start()


def test_an_unknown_shortcut_raises(rig):
    with pytest.raises(ValueError, match="not_a_key"):
        rig.start("not_a_key")

    assert rig.listeners == []


def test_a_shortcut_of_one_character_raises(rig):
    with pytest.raises(ValueError, match="shortcut"):
        rig.start("a")


def test_a_shortcut_in_angle_brackets_is_accepted(rig):
    listener = rig.start("<alt_r>")

    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_missing_permissions_raise_and_are_requested_once(qapp):
    rig = Rig(missing=[Permission.ACCESSIBILITY])

    with pytest.raises(PermissionMissing) as raised:
        rig.start()

    assert raised.value.args
    assert rig.mac.adapter.permission_checks.requested == [Permission.ACCESSIBILITY]
    assert rig.listeners == []


def test_a_tap_of_the_shortcut_toggles(rig):
    listener = rig.start()

    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_the_shortcut_tap_and_the_double_escape_are_logged(rig, caplog):
    listener = rig.start()

    with caplog.at_level("INFO"):
        listener.tap(Key.alt_r)
        listener.tap(Key.esc)
        rig.clock.advance(0.5)
        listener.tap(Key.esc)

    assert "shortcut tap received" in caplog.text
    assert "double escape received" in caplog.text


def test_a_stale_press_of_another_key_does_not_block_a_clean_tap(rig):
    listener = rig.start()
    listener.press(KeyCode.from_char("a"))

    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_another_key_pressed_between_the_shortcut_press_and_release_does_not_fire(rig):
    listener = rig.start()

    listener.press(Key.alt_r)
    listener.press(KeyCode.from_char("a"))
    listener.release(Key.alt_r)

    assert rig.calls == []


def test_another_key_released_between_the_shortcut_press_and_release_still_fires(rig):
    listener = rig.start()

    listener.press(Key.alt_r)
    listener.release(KeyCode.from_char("a"))
    listener.release(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_two_taps_toggle_twice(rig):
    listener = rig.start()

    listener.tap(Key.alt_r)
    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle", "toggle"]


def test_the_plain_option_key_is_not_the_right_option_shortcut(rig):
    listener = rig.start("alt_r")

    listener.tap(Key.alt)

    assert rig.calls == []


def test_a_key_pressed_while_the_shortcut_is_held_is_a_combination(rig):
    listener = rig.start()

    listener.press(Key.alt_r)
    listener.tap(KeyCode.from_char("e"))
    listener.release(Key.alt_r)

    assert rig.calls == []


def test_a_key_pressed_and_released_before_the_shortcut_does_not_block_it(rig):
    listener = rig.start()

    listener.tap(Key.cmd)
    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_a_combination_does_not_leak_into_the_next_tap(rig):
    listener = rig.start()
    listener.press(Key.alt_r)
    listener.tap(KeyCode.from_char("e"))
    listener.release(Key.alt_r)

    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_key_repeat_of_the_shortcut_toggles_once(rig):
    listener = rig.start()

    listener.press(Key.alt_r)
    listener.press(Key.alt_r)
    listener.press(Key.alt_r)
    listener.release(Key.alt_r)

    assert rig.calls == ["toggle"]


def test_two_escape_presses_within_one_second_stop(rig):
    listener = rig.start()

    listener.tap(Key.esc)
    rig.clock.advance(0.9)
    listener.tap(Key.esc)

    assert rig.calls == ["stop"]


def test_the_second_escape_at_exactly_one_second_stops(rig):
    listener = rig.start()

    listener.tap(Key.esc)
    rig.clock.advance(1.0)
    listener.tap(Key.esc)

    assert rig.calls == ["stop"]


def test_two_escape_presses_more_than_one_second_apart_do_not_stop(rig):
    listener = rig.start()

    listener.tap(Key.esc)
    rig.clock.advance(1.1)
    listener.tap(Key.esc)

    assert rig.calls == []


def test_a_late_second_escape_counts_as_the_first_of_a_new_pair(rig):
    listener = rig.start()
    listener.tap(Key.esc)
    rig.clock.advance(1.1)
    listener.tap(Key.esc)

    rig.clock.advance(0.5)
    listener.tap(Key.esc)

    assert rig.calls == ["stop"]


def test_one_escape_press_held_with_key_repeat_does_not_stop(rig):
    listener = rig.start()

    listener.press(Key.esc)
    rig.clock.advance(0.1)
    listener.press(Key.esc)
    rig.clock.advance(0.1)
    listener.press(Key.esc)
    listener.release(Key.esc)

    assert rig.calls == []


def test_a_held_escape_with_repeat_then_a_second_press_stops_once(rig):
    listener = rig.start()
    listener.press(Key.esc)
    rig.clock.advance(0.1)
    listener.press(Key.esc)
    listener.release(Key.esc)

    rig.clock.advance(0.1)
    listener.tap(Key.esc)

    assert rig.calls == ["stop"]


def test_three_escape_presses_stop_once(rig):
    listener = rig.start()

    listener.tap(Key.esc)
    listener.tap(Key.esc)
    listener.tap(Key.esc)

    assert rig.calls == ["stop"]


def test_escape_does_not_toggle_and_the_shortcut_does_not_stop(rig):
    listener = rig.start()

    listener.tap(Key.esc)
    listener.tap(Key.alt_r)
    listener.tap(Key.alt_r)

    assert rig.calls == ["toggle", "toggle"]


def test_escape_between_the_shortcut_press_and_release_makes_a_combination(rig):
    listener = rig.start()

    listener.press(Key.alt_r)
    listener.tap(Key.esc)
    listener.release(Key.alt_r)

    assert rig.calls == []


def test_callbacks_from_the_listener_thread_run_on_the_main_thread(rig, qtbot):
    threads = []
    rig.mac.start(
        "alt_r",
        lambda: threads.append(QThread.currentThread()),
        lambda: threads.append(QThread.currentThread()),
        rig.panel_window,
        rig.mouse_failures.append,
    )
    listener = rig.listeners[-1]

    worker = threading.Thread(
        target=lambda: (listener.tap(Key.alt_r), listener.tap(Key.esc), listener.tap(Key.esc))
    )
    worker.start()
    worker.join()
    qtbot.waitUntil(lambda: len(threads) == 2, timeout=2000)

    assert threads == [QGuiApplication.instance().thread()] * 2


def test_close_stops_the_listener(rig):
    listener = rig.start()

    rig.mac.close()

    assert listener.stopped


def test_close_without_start_is_allowed(rig):
    rig.mac.close()


def test_close_twice_stops_the_listener_once_and_does_not_raise(rig):
    listener = rig.start()

    rig.mac.close()
    rig.mac.close()

    assert listener.stopped


def test_a_call_queued_before_close_does_not_run_after_it(rig, qtbot):
    listener = rig.start()
    worker = threading.Thread(target=lambda: listener.tap(Key.alt_r))
    worker.start()
    worker.join()

    rig.mac.close()
    qtbot.wait(50)

    assert rig.calls == []


def test_start_after_close_raises(rig):
    rig.start()
    rig.mac.close()

    with pytest.raises(RuntimeError, match="closed"):
        rig.start()


def test_restore_focus_activates_the_application_that_was_in_front_at_start(rig):
    rig.start()
    rig.workspace.front = FakeApplication(OWN_PID)

    rig.mac.restore_focus()

    assert [app.pid for app in rig.workspace.activated] == [TARGET_PID]


def test_restore_focus_follows_the_application_in_front_at_the_latest_shortcut(rig):
    listener = rig.start()
    rig.workspace.front = FakeApplication(TARGET_PID + 1)
    listener.tap(Key.alt_r)
    rig.workspace.front = FakeApplication(OWN_PID)

    rig.mac.restore_focus()

    assert [app.pid for app in rig.workspace.activated] == [TARGET_PID + 1]


def test_the_own_application_in_front_is_never_the_target(rig):
    listener = rig.start()
    rig.workspace.front = FakeApplication(OWN_PID)
    listener.tap(Key.alt_r)

    rig.mac.restore_focus()

    assert [app.pid for app in rig.workspace.activated] == [TARGET_PID]


def test_restore_focus_with_no_target_raises(qapp):
    rig = Rig()
    rig.workspace.front = FakeApplication(OWN_PID)

    with pytest.raises(FocusError):
        rig.mac.restore_focus()

    assert rig.workspace.activated == []


def test_restore_focus_off_the_main_thread_raises(rig):
    rig.start()
    errors = []

    def attempt():
        try:
            rig.mac.restore_focus()
        except RuntimeError as error:
            errors.append(error)

    worker = threading.Thread(target=attempt)
    worker.start()
    worker.join()

    assert len(errors) == 1
    assert rig.workspace.activated == []


def test_place_puts_the_panel_at_the_top_center_and_the_notices_at_the_top_right(rig):
    panel = QWindow()
    panel.resize(400, 80)
    notices = QWindow()
    notices.resize(300, 500)
    area = QGuiApplication.primaryScreen().availableGeometry()

    rig.mac.place(panel, notices)

    assert (panel.x(), panel.y()) == (area.x() + (area.width() - 400) // 2, area.y())
    assert (notices.x(), notices.y()) == (area.x() + area.width() - 300, area.y())


def test_restore_focus_follows_an_app_switched_to_without_any_shortcut(rig):
    rig.start()
    rig.workspace.switch_to(FakeApplication(TARGET_PID + 7))
    rig.workspace.switch_to(FakeApplication(OWN_PID))

    rig.mac.restore_focus()

    assert [app.pid for app in rig.workspace.activated] == [TARGET_PID + 7]


def test_close_removes_the_activation_observer(rig):
    rig.start()

    rig.mac.close()

    assert rig.workspace.observers == {}


def test_restore_focus_raises_when_the_application_does_not_come_forward(rig):
    rig.start()
    rig.workspace.refuses = True

    with pytest.raises(FocusError, match="did not come forward"):
        rig.mac.restore_focus()


def test_restore_focus_raises_when_the_application_never_reaches_the_front(rig, monkeypatch):
    rig.start()
    rig.workspace.front = FakeApplication(OWN_PID)
    monkeypatch.setattr(rig.workspace, "activate", lambda application: True)
    monkeypatch.setattr(mac_module, "FOCUS_WAIT_S", 0.05)
    monkeypatch.setattr(mac_module, "FOCUS_POLL_S", 0.001)

    with pytest.raises(FocusError, match="did not reach the front"):
        rig.mac.restore_focus()


def test_missing_input_monitoring_is_requested_once_and_raises(qapp):
    rig = Rig(monitoring=False)

    with pytest.raises(InputMonitoringMissing, match="Input Monitoring"):
        rig.start()

    assert rig.input_monitoring.requests == 1
    assert rig.listeners == []


def test_a_listener_that_dies_after_start_raises_and_is_cleaned_up(qapp):
    rig = Rig(listener_alive=False)

    with pytest.raises(InputMonitoringMissing, match="Input Monitoring"):
        rig.start()

    assert rig.listeners[0].waited
    assert rig.listeners[0].stopped
    assert rig.workspace.observers == {}


def test_a_live_listener_is_waited_for_before_start_returns(rig):
    listener = rig.start()

    assert listener.waited


def test_name_process_sets_the_bundle_name_and_the_process_name():
    info = mac_module.AppKit.NSBundle.mainBundle().infoDictionary()
    process = mac_module.AppKit.NSProcessInfo.processInfo()
    old_bundle_name, old_process_name = info.get("CFBundleName"), process.processName()

    mac_module.name_process("NamedForTest")

    try:
        assert info["CFBundleName"] == "NamedForTest"
        assert process.processName() == "NamedForTest"
    finally:
        process.setProcessName_(old_process_name)
        if old_bundle_name is None:
            del info["CFBundleName"]
        else:
            info["CFBundleName"] = old_bundle_name


def test_name_process_gives_qt_the_microphone_reason_from_the_main_bundle():
    info = mac_module.AppKit.NSBundle.mainBundle().infoDictionary()
    process = mac_module.AppKit.NSProcessInfo.processInfo()
    old_bundle_name, old_process_name = info.get("CFBundleName"), process.processName()
    old_reason = info.get("NSMicrophoneUsageDescription")

    mac_module.name_process("NamedForTest")

    try:
        bundle = mac_module.AppKit.NSBundle.mainBundle()
        assert (
            bundle.objectForInfoDictionaryKey_("NSMicrophoneUsageDescription")
            == mac_module.MICROPHONE_REASON
        )
    finally:
        process.setProcessName_(old_process_name)
        for key, old in (
            ("CFBundleName", old_bundle_name),
            ("NSMicrophoneUsageDescription", old_reason),
        ):
            if old is None:
                del info[key]
            else:
                info[key] = old


def test_request_permissions_asks_for_every_missing_one_at_once(qapp):
    rig = Rig(missing=[Permission.SCREEN_RECORDING, Permission.ACCESSIBILITY], monitoring=False)

    names = rig.mac.request_permissions()

    assert names == ["Screen Recording", "Accessibility", "Input Monitoring"]
    assert rig.mac.adapter.permission_checks.requested == [
        Permission.SCREEN_RECORDING,
        Permission.ACCESSIBILITY,
    ]
    assert rig.input_monitoring.requests == 1


def test_request_permissions_with_everything_granted_asks_nothing(rig):
    assert rig.mac.request_permissions() == []
    assert rig.mac.adapter.permission_checks.requested == []
    assert rig.input_monitoring.requests == 0
