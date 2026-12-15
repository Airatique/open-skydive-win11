import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF
from PySide6.QtQuick import QQuickWindow

from open_skydive.desktop import BatchStep
from open_skydive.panel.panel import Panel

LONG_LABEL = (
    "Click the blue Save button in the toolbar at the top of the document window, "
    "right next to the share menu and the print button"
)


@pytest.fixture
def panel(qapp):
    created = Panel()
    created.notices_window.setProperty("motionMs", 0)
    created.show()
    created.set_show_steps(True)
    assert isinstance(created.notices_window, QQuickWindow)
    yield created
    created.close()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def batch(*labels, start=0):
    return [
        BatchStep(f"s{start + i}", label, "playing" if i == 0 else "queued")
        for i, label in enumerate(labels)
    ]


def steps_of(window):
    found = []
    pending = [window.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == "step" and item.isVisible():
            found.append(item)
        pending.extend(item.childItems())
    return sorted(found, key=lambda item: item.mapToScene(QPointF(0, 0)).y())


def shown_labels(window):
    return [item.property("text") for item in steps_of(window)]


def settled(qtbot, window, labels):
    qtbot.waitUntil(lambda: shown_labels(window) == labels, timeout=3000)


def test_steps_show_in_order_with_the_playing_step_on_top(qtbot, panel):
    panel.set_steps(batch("Click Save", 'Type "Agenda"', "Press enter"))

    settled(qtbot, panel.notices_window, ["Click Save", 'Type "Agenda"', "Press enter"])
    states = [item.property("stepState") for item in steps_of(panel.notices_window)]

    assert states == ["playing", "queued", "queued"]
    assert panel.notices_window.isVisible()


def test_an_ended_step_leaves_from_the_top_and_new_steps_join_at_the_bottom(qtbot, panel):
    panel.set_steps(batch("Click Save", 'Type "Agenda"'))
    settled(qtbot, panel.notices_window, ["Click Save", 'Type "Agenda"'])

    panel.set_steps(
        [
            BatchStep("s1", 'Type "Agenda"', "playing"),
            BatchStep("s2", "Press enter", "queued"),
            BatchStep("s3", "Wait 1 s", "queued"),
        ]
    )

    settled(qtbot, panel.notices_window, ['Type "Agenda"', "Press enter", "Wait 1 s"])
    assert steps_of(panel.notices_window)[0].property("stepState") == "playing"


def test_the_queued_steps_are_dimmed_and_the_playing_step_is_not(qtbot, panel):
    panel.set_steps(batch("Click Save", 'Type "Agenda"'))
    settled(qtbot, panel.notices_window, ["Click Save", 'Type "Agenda"'])
    qtbot.wait(20)

    bubbles = [item.childItems()[0] for item in steps_of(panel.notices_window)]

    assert bubbles[0].opacity() == 1
    assert bubbles[1].opacity() < 1


def test_a_long_step_wraps_in_full_inside_the_window(qtbot, panel):
    panel.set_steps(batch(LONG_LABEL))
    settled(qtbot, panel.notices_window, [LONG_LABEL])

    item = steps_of(panel.notices_window)[0]
    label = next(
        child for child in item.childItems()[0].childItems() if child.objectName() == "stepText"
    )

    assert label.property("lineCount") > 1
    assert label.property("truncated") is False
    assert item.mapToScene(QPointF(item.width(), 0)).x() <= panel.notices_window.width()


def test_the_steps_stay_hidden_while_the_view_is_off(qtbot, panel):
    panel.set_show_steps(False)

    panel.set_steps(batch("Click Save"))
    qtbot.wait(20)

    assert shown_labels(panel.notices_window) == []
    assert not panel.notices_window.isVisible()


def test_turning_the_view_on_shows_the_current_steps(qtbot, panel):
    panel.set_show_steps(False)
    panel.set_steps(batch("Click Save"))

    panel.set_show_steps(True)

    settled(qtbot, panel.notices_window, ["Click Save"])


def test_the_steps_clear_when_the_task_stops_running(qtbot, panel):
    panel.set_running(True)
    panel.set_steps(batch("Click Save", "Press enter"))
    settled(qtbot, panel.notices_window, ["Click Save", "Press enter"])

    panel.set_running(False)

    settled(qtbot, panel.notices_window, [])
    qtbot.waitUntil(lambda: not panel.notices_window.isVisible(), timeout=3000)


def test_steps_sit_below_the_notices(qtbot, panel):
    panel.notify("Opened Calendar")
    panel.set_steps(batch("Click Save"))
    settled(qtbot, panel.notices_window, ["Click Save"])

    notice = next(
        item
        for item in panel.notices_window.contentItem().childItems()[0].childItems()
        if item.objectName() == "notice"
    )
    step = steps_of(panel.notices_window)[0]

    assert step.mapToScene(QPointF(0, 0)).y() > notice.mapToScene(QPointF(0, 0)).y()


def label_of(item):
    return next(
        child for child in item.childItems()[0].childItems() if child.objectName() == "stepText"
    )


def test_a_done_step_stays_struck_and_dimmed_and_a_failed_step_shows_in_red(qtbot, panel):
    panel.set_steps(
        [
            BatchStep("s0", "Click Save", "done"),
            BatchStep("s1", 'Type "Agenda"', "failed"),
            BatchStep("s2", "Press enter", "playing"),
        ]
    )
    settled(qtbot, panel.notices_window, ["Click Save", 'Type "Agenda"', "Press enter"])
    qtbot.wait(20)

    done, failed, playing = steps_of(panel.notices_window)

    assert label_of(done).property("font").strikeOut() is True
    assert done.childItems()[0].opacity() < playing.childItems()[0].opacity()
    assert label_of(failed).property("color").name() == "#ff9b8f"
    assert label_of(playing).property("font").strikeOut() is False


def test_a_long_task_keeps_its_newest_steps_on_the_screen(qtbot, panel):
    many = [BatchStep(f"s{i}", f"Step number {i}", "done") for i in range(80)]
    many.append(BatchStep("s80", "The newest step", "queued"))
    panel.set_steps(many)
    window = panel.notices_window
    screen = window.screen().availableGeometry()
    qtbot.waitUntil(lambda: len(steps_of(window)) == len(many), timeout=3000)
    qtbot.wait(20)

    newest = steps_of(window)[-1]
    bottom = newest.mapToScene(QPointF(0, newest.height())).y()

    assert window.height() <= screen.height()
    assert bottom <= window.height()


SHORT_LIFETIME_MS = 40


@pytest.fixture
def quick_panel(qapp):
    created = Panel(ended_step_lifetime_ms=SHORT_LIFETIME_MS)
    created.notices_window.setProperty("motionMs", 0)
    created.show()
    created.set_show_steps(True)
    yield created
    created.close()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def top_of(window, label):
    item = next(item for item in steps_of(window) if item.property("text") == label)
    return item.mapToScene(QPointF(0, 0)).y()


def test_an_ended_step_leaves_after_its_lifetime_and_the_rest_move_up(qtbot, quick_panel):
    window = quick_panel.notices_window
    quick_panel.set_steps(
        [
            BatchStep("s0", "Click Save", "done"),
            BatchStep("s1", 'Type "Agenda"', "failed"),
            BatchStep("s2", "Press enter", "playing"),
        ]
    )
    settled(qtbot, window, ["Click Save", 'Type "Agenda"', "Press enter"])
    qtbot.wait(20)
    before = top_of(window, "Press enter")

    settled(qtbot, window, ["Press enter"])
    qtbot.wait(20)

    assert top_of(window, "Press enter") < before


def test_a_step_still_reported_done_does_not_come_back(qtbot, quick_panel):
    window = quick_panel.notices_window
    steps = [BatchStep("s0", "Click Save", "done"), BatchStep("s1", "Press enter", "playing")]
    quick_panel.set_steps(steps)
    settled(qtbot, window, ["Click Save", "Press enter"])
    settled(qtbot, window, ["Press enter"])

    quick_panel.set_steps([*steps, BatchStep("s2", "Wait 1 s", "queued")])
    qtbot.wait(100)

    assert shown_labels(window) == ["Press enter", "Wait 1 s"]


def test_a_step_that_plays_again_after_it_failed_shows_again(qtbot, quick_panel):
    window = quick_panel.notices_window
    quick_panel.set_steps([BatchStep("s0", "Click Save", "failed")])
    settled(qtbot, window, ["Click Save"])
    settled(qtbot, window, [])

    quick_panel.set_steps([BatchStep("s0", "Click Save", "playing")])

    settled(qtbot, window, ["Click Save"])
