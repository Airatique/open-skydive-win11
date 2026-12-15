import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickWindow

from open_skydive.panel import hover as hover_module
from open_skydive.panel.panel import Panel


class FakeApplication:
    state = Qt.ApplicationState.ApplicationInactive

    @classmethod
    def applicationState(cls):
        return cls.state

    mouseButtons = staticmethod(QGuiApplication.mouseButtons)
    sendEvent = staticmethod(QGuiApplication.sendEvent)


class FakeCursor:
    position = QPoint(-10000, -10000)

    @classmethod
    def pos(cls):
        return cls.position


@pytest.fixture
def panel(qapp):
    created = Panel()
    created.show()
    yield created
    created.close()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


@pytest.fixture
def app_state(monkeypatch):
    monkeypatch.setattr(hover_module, "QGuiApplication", FakeApplication)
    monkeypatch.setattr(hover_module, "QCursor", FakeCursor)
    monkeypatch.setattr(FakeApplication, "state", Qt.ApplicationState.ApplicationInactive)
    monkeypatch.setattr(FakeCursor, "position", QPoint(-10000, -10000))
    return FakeApplication


def find_item(window, name):
    assert isinstance(window, QQuickWindow)
    pending = [window.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == name:
            return item
        pending.extend(item.childItems())
    raise LookupError(name)


def move_cursor_to(window, item):
    FakeCursor.position = window.mapToGlobal(
        item.mapToScene(item.boundingRect().center()).toPoint()
    )


def move_cursor_away(window):
    FakeCursor.position = window.mapToGlobal(QPoint(-50, -50))


def test_hovering_the_orb_while_another_app_is_active_shows_the_keyboard_and_tooltip(
    qtbot, panel, app_state
):
    window = panel.input_window
    window.setProperty("tooltipDelayMs", 30)
    keyboard = find_item(window, "keyboardButton")
    tooltip = find_item(window, "orbTooltip")
    assert keyboard.opacity() == 0
    move_cursor_to(window, find_item(window, "orb"))
    qtbot.waitUntil(lambda: keyboard.opacity() == 1, timeout=2000)
    qtbot.waitUntil(tooltip.isVisible, timeout=2000)


def test_leaving_the_orb_while_another_app_is_active_hides_them_again(qtbot, panel, app_state):
    window = panel.input_window
    window.setProperty("tooltipDelayMs", 30)
    keyboard = find_item(window, "keyboardButton")
    tooltip = find_item(window, "orbTooltip")
    move_cursor_to(window, find_item(window, "orb"))
    qtbot.waitUntil(tooltip.isVisible, timeout=2000)
    move_cursor_away(window)
    qtbot.waitUntil(lambda: keyboard.opacity() == 0 and not tooltip.isVisible(), timeout=2000)


def test_hover_is_left_to_qt_while_the_app_is_active(qtbot, panel, app_state, monkeypatch):
    sent = []
    monkeypatch.setattr(
        FakeApplication, "sendEvent", staticmethod(lambda window, event: sent.append(event.type()))
    )
    app_state.state = Qt.ApplicationState.ApplicationActive
    window = panel.input_window
    move_cursor_to(window, find_item(window, "orb"))
    qtbot.wait(200)
    assert sent == []
    app_state.state = Qt.ApplicationState.ApplicationInactive
    qtbot.waitUntil(lambda: QEvent.Type.MouseMove in sent, timeout=2000)


def test_hover_waits_while_a_mouse_button_is_held(qtbot, panel, app_state, monkeypatch):
    sent = []
    monkeypatch.setattr(
        FakeApplication, "sendEvent", staticmethod(lambda window, event: sent.append(event.type()))
    )
    monkeypatch.setattr(
        FakeApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.LeftButton)
    )
    window = panel.input_window
    move_cursor_to(window, find_item(window, "orb"))
    qtbot.wait(200)
    assert sent == []


def test_the_cursor_at_the_far_end_of_the_orb_row_keeps_the_keyboard_hidden(
    qtbot, panel, app_state
):
    window = panel.input_window
    keyboard = find_item(window, "keyboardButton")
    orb = find_item(window, "orb")
    orb_y = orb.mapToScene(orb.boundingRect().center()).toPoint().y()
    FakeCursor.position = window.mapToGlobal(QPoint(10, orb_y))
    qtbot.wait(300)
    assert keyboard.opacity() == 0
    move_cursor_to(window, keyboard)
    qtbot.waitUntil(lambda: keyboard.opacity() == 1, timeout=2000)
