# Windows 11 port: exercise the platform-neutral Qt tests on Windows too.
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtQuick import QQuickWindow

from open_skydive.adapters.panel_mouse import (
    HIDDEN_PANEL,
    ClickRouter,
    MouseButton,
    MouseInput,
    MouseKind,
    MouseTap,
    PanelMouse,
    PanelShape,
    Route,
    ShapeBoard,
    read_mouse_input,
    read_panel_shape,
)
from open_skydive.panel.panel import Panel

if sys.platform == "darwin":
    import Quartz

quartz_only = pytest.mark.skipif(sys.platform != "darwin", reason="Requires macOS Quartz")

OWN_PID = 4242
PANEL = PanelShape(QRectF(100, 0, 600, 120), (QRectF(380, 16, 40, 40),))
BUTTON = (400.0, 36.0)
EMPTY_PANEL_SPACE = (150.0, 100.0)
OUTSIDE = (900.0, 500.0)


def user(kind, at, button=MouseButton.LEFT):
    return MouseInput(kind, at[0], at[1], from_this_app=False, button=button)


def agent(kind, at, button=MouseButton.LEFT):
    return MouseInput(kind, at[0], at[1], from_this_app=True, button=button)


def routes(router, events, shape=PANEL):
    return [router.route(event, shape) for event in events]


def test_an_agent_click_on_a_panel_button_passes_to_the_app_below():
    router = ClickRouter()

    taken = routes(router, [agent(MouseKind.PRESS, BUTTON), agent(MouseKind.RELEASE, BUTTON)])

    assert taken == [Route.PASS, Route.PASS]


def test_a_user_click_on_a_panel_button_goes_only_to_the_panel():
    router = ClickRouter()

    taken = routes(router, [user(MouseKind.PRESS, BUTTON), user(MouseKind.RELEASE, BUTTON)])

    assert taken == [Route.TAKE, Route.TAKE]


def test_a_user_click_on_empty_panel_space_passes_to_the_app_below():
    router = ClickRouter()

    taken = routes(
        router,
        [user(MouseKind.PRESS, EMPTY_PANEL_SPACE), user(MouseKind.RELEASE, EMPTY_PANEL_SPACE)],
    )

    assert taken == [Route.PASS, Route.PASS]


def test_a_user_drag_that_starts_on_a_button_stays_with_the_panel_until_release():
    router = ClickRouter()

    taken = routes(
        router,
        [
            user(MouseKind.PRESS, BUTTON),
            user(MouseKind.DRAG, OUTSIDE),
            user(MouseKind.RELEASE, OUTSIDE),
            user(MouseKind.PRESS, OUTSIDE),
        ],
    )

    assert taken == [Route.TAKE, Route.TAKE, Route.TAKE, Route.PASS]


def test_a_user_drag_that_starts_outside_never_reaches_the_panel():
    router = ClickRouter()

    taken = routes(
        router,
        [
            user(MouseKind.PRESS, OUTSIDE),
            user(MouseKind.DRAG, BUTTON),
            user(MouseKind.RELEASE, BUTTON),
        ],
    )

    assert taken == [Route.PASS, Route.PASS, Route.PASS]


def test_an_agent_event_during_a_user_gesture_passes_and_the_gesture_goes_on():
    router = ClickRouter()

    taken = routes(
        router,
        [
            user(MouseKind.PRESS, BUTTON),
            agent(MouseKind.PRESS, BUTTON),
            agent(MouseKind.RELEASE, BUTTON),
            user(MouseKind.RELEASE, BUTTON),
        ],
    )

    assert taken == [Route.TAKE, Route.PASS, Route.PASS, Route.TAKE]


def test_user_moves_over_the_panel_are_shown_to_it_and_leaving_is_told_once():
    router = ClickRouter()

    taken = routes(
        router,
        [
            user(MouseKind.MOVE, OUTSIDE, None),
            user(MouseKind.MOVE, EMPTY_PANEL_SPACE, None),
            user(MouseKind.MOVE, BUTTON, None),
            user(MouseKind.MOVE, OUTSIDE, None),
            user(MouseKind.MOVE, OUTSIDE, None),
        ],
    )

    assert taken == [Route.PASS, Route.SHOW, Route.SHOW, Route.LEAVE, Route.PASS]


def test_an_agent_move_while_the_user_hovers_makes_the_panel_leave_hover():
    router = ClickRouter()

    taken = routes(
        router,
        [
            user(MouseKind.MOVE, BUTTON, None),
            agent(MouseKind.MOVE, BUTTON, None),
            agent(MouseKind.MOVE, BUTTON, None),
        ],
    )

    assert taken == [Route.SHOW, Route.LEAVE, Route.PASS]


def test_a_hidden_panel_takes_nothing():
    router = ClickRouter()

    taken = routes(
        router,
        [user(MouseKind.MOVE, BUTTON, None), user(MouseKind.PRESS, BUTTON)],
        HIDDEN_PANEL,
    )

    assert taken == [Route.PASS, Route.PASS]


def mouse_event(event_type, at, button, source_pid, click_state=1):
    event = Quartz.CGEventCreateMouseEvent(None, event_type, at, button)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGEventSourceUnixProcessID, source_pid)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, click_state)
    Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskShift)
    return event


@quartz_only
def test_a_quartz_event_is_read_with_its_source_button_clicks_and_modifiers():
    event = mouse_event(
        Quartz.kCGEventRightMouseDown, BUTTON, Quartz.kCGMouseButtonRight, OWN_PID, 2
    )

    mouse = read_mouse_input(Quartz.kCGEventRightMouseDown, event, OWN_PID)

    assert mouse == MouseInput(
        MouseKind.PRESS,
        BUTTON[0],
        BUTTON[1],
        from_this_app=True,
        button=MouseButton.RIGHT,
        clicks=2,
        modifiers=Qt.KeyboardModifier.ShiftModifier,
    )
    assert not read_mouse_input(Quartz.kCGEventRightMouseDown, event, OWN_PID + 1).from_this_app


@quartz_only
def test_the_tap_drops_a_taken_event_and_hands_it_to_the_panel():
    board = ShapeBoard()
    board.publish(PANEL)
    delivered = []
    tap = MouseTap(OWN_PID, board, lambda *pair: delivered.append(pair), pytest.fail)
    users_press = mouse_event(Quartz.kCGEventLeftMouseDown, BUTTON, Quartz.kCGMouseButtonLeft, 0)
    agents_press = mouse_event(
        Quartz.kCGEventLeftMouseDown, BUTTON, Quartz.kCGMouseButtonLeft, OWN_PID
    )

    assert tap.seen(None, Quartz.kCGEventLeftMouseDown, users_press, None) is None
    assert tap.seen(None, Quartz.kCGEventLeftMouseDown, agents_press, None) is agents_press
    assert [route for _, route in delivered] == [Route.TAKE]


@quartz_only
def test_a_tap_that_breaks_on_an_event_passes_it_and_reports_once():
    board = ShapeBoard()
    failures = []
    tap = MouseTap(OWN_PID, board, lambda *pair: None, failures.append)
    tap.board = None
    press = mouse_event(Quartz.kCGEventLeftMouseDown, BUTTON, Quartz.kCGMouseButtonLeft, 0)

    assert tap.seen(None, Quartz.kCGEventLeftMouseDown, press, None) is press
    assert tap.seen(None, Quartz.kCGEventLeftMouseDown, press, None) is press
    assert len(failures) == 1


class FakeTap:
    def __init__(self, own_pid, board, deliver, on_failure):
        self.own_pid = own_pid
        self.board = board
        self.deliver = deliver
        self.on_failure = on_failure
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


@pytest.fixture
def panel(qapp):
    created = Panel()
    created.show()
    yield created
    created.close()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


@pytest.fixture
def panel_mouse(panel):
    made = PanelMouse(panel.input_window, OWN_PID, FakeTap)
    made.start()
    yield made
    made.close()


def find_item(window, name):
    pending = [window.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == name:
            return item
        pending.extend(item.childItems())
    raise LookupError(name)


def global_center(window, item):
    local = item.mapToScene(item.boundingRect().center())
    return (window.x() + local.x(), window.y() + local.y())


def hand_over(panel_mouse, kind, at, route, button=MouseButton.LEFT):
    panel_mouse.hand_over(user(kind, at, button), route)


def test_the_panel_shape_has_its_buttons_and_not_its_empty_space(panel):
    window = panel.input_window
    shape = read_panel_shape(window)

    orb = global_center(window, find_item(window, "orb"))
    assert shape.covers(*orb)
    assert shape.clicks_at(*orb)
    assert shape.covers(window.x() + 5, window.y() + 5)
    assert not shape.clicks_at(window.x() + 5, window.y() + 5)


def test_a_button_faded_to_nothing_takes_no_clicks_until_it_shows(qtbot, panel, panel_mouse):
    window = panel.input_window
    keyboard = find_item(window, "keyboardButton")
    spot = global_center(window, keyboard)
    assert keyboard.opacity() == 0
    assert not read_panel_shape(window).clicks_at(*spot)

    hand_over(panel_mouse, MouseKind.MOVE, spot, Route.SHOW, None)

    qtbot.waitUntil(lambda: read_panel_shape(window).clicks_at(*spot), timeout=2000)


def test_a_hidden_panel_has_no_shape(panel):
    panel.input_window.setProperty("shown", False)

    assert read_panel_shape(panel.input_window) == HIDDEN_PANEL


def test_the_panel_mouse_starts_the_tap_with_the_own_pid_and_publishes_the_shape(panel_mouse):
    assert panel_mouse.tap.started
    assert panel_mouse.tap.own_pid == OWN_PID
    assert panel_mouse.board.current() == read_panel_shape(panel_mouse.window)


def test_the_panel_mouse_stops_the_tap_on_close(panel):
    made = PanelMouse(panel.input_window, OWN_PID, FakeTap)
    made.start()

    made.close()

    assert made.tap.stopped


def test_a_handed_over_click_on_the_orb_toggles_listening(qtbot, panel, panel_mouse):
    window = panel.input_window
    orb = global_center(window, find_item(window, "orb"))

    with qtbot.waitSignal(panel.toggle_requested, timeout=2000):
        hand_over(panel_mouse, MouseKind.PRESS, orb, Route.TAKE)
        hand_over(panel_mouse, MouseKind.RELEASE, orb, Route.TAKE)


def test_a_handed_over_right_click_on_the_orb_opens_the_menu(qtbot, panel, panel_mouse):
    window = panel.input_window
    orb = global_center(window, find_item(window, "orb"))

    hand_over(panel_mouse, MouseKind.PRESS, orb, Route.TAKE, MouseButton.RIGHT)
    hand_over(panel_mouse, MouseKind.RELEASE, orb, Route.TAKE, MouseButton.RIGHT)

    assert window.property("menuOpen")


def test_a_handed_over_drag_of_the_orb_moves_the_panel_and_does_not_toggle(
    qtbot, panel, panel_mouse
):
    window = panel.input_window
    toggles = []
    panel.toggle_requested.connect(lambda: toggles.append(True))
    start = QPointF(window.position())
    orb = global_center(window, find_item(window, "orb"))
    dropped = (orb[0] + 60, orb[1] + 30)

    hand_over(panel_mouse, MouseKind.PRESS, orb, Route.TAKE)
    hand_over(panel_mouse, MouseKind.DRAG, (orb[0] + 30, orb[1] + 15), Route.TAKE)
    hand_over(panel_mouse, MouseKind.DRAG, dropped, Route.TAKE)
    hand_over(panel_mouse, MouseKind.RELEASE, dropped, Route.TAKE)

    assert QPointF(window.position()) - start == QPointF(60, 30)
    assert toggles == []


def test_hovering_the_orb_shows_the_keyboard_and_tooltip_and_leaving_hides_them(
    qtbot, panel, panel_mouse
):
    window = panel.input_window
    window.setProperty("tooltipDelayMs", 30)
    keyboard = find_item(window, "keyboardButton")
    tooltip = find_item(window, "orbTooltip")
    assert keyboard.opacity() == 0

    hand_over(
        panel_mouse,
        MouseKind.MOVE,
        global_center(window, find_item(window, "orb")),
        Route.SHOW,
        None,
    )

    qtbot.waitUntil(lambda: keyboard.opacity() == 1, timeout=2000)
    qtbot.waitUntil(tooltip.isVisible, timeout=2000)
    hand_over(panel_mouse, MouseKind.MOVE, OUTSIDE, Route.LEAVE, None)
    qtbot.waitUntil(lambda: keyboard.opacity() == 0 and not tooltip.isVisible(), timeout=2000)


def test_the_input_window_never_takes_mouse_events_from_macos(panel):
    window = panel.input_window
    assert isinstance(window, QQuickWindow)

    assert window.flags() & Qt.WindowType.WindowTransparentForInput
    window.setProperty("typing", True)
    assert window.flags() & Qt.WindowType.WindowTransparentForInput
    assert not window.flags() & Qt.WindowType.WindowDoesNotAcceptFocus
    window.setProperty("typing", False)
    assert window.flags() & Qt.WindowType.WindowDoesNotAcceptFocus
