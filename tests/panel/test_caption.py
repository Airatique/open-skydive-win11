import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

from open_skydive.panel.caption import (
    CURSOR_OFFSET,
    SCREEN_MARGIN,
    Caption,
    place_caption,
)

SCREEN = QRect(0, 0, 1000, 700)
SIZE = (200, 40)
RENDER_DIRECTORY = Path(__file__).resolve().parents[2] / "tmp" / "captions"
LONG_TEXT = "Clicking the Save button in the toolbar, then waiting for the dialog that asks where to put the file, and picking the Documents folder before pressing the blue Save button again."


@pytest.fixture
def caption(qapp):
    created = Caption()
    yield created
    created.close()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def text_items(caption):
    found = []
    pending = [caption.window.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == "captionText":
            found.append(item)
        pending.extend(item.childItems())
    return found


def rect_of(caption):
    window = caption.window
    return QRect(window.position(), window.size())


def test_window_never_takes_focus_or_clicks(caption):
    flags = caption.window.flags()
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.FramelessWindowHint


def test_showing_a_message_creates_one_visible_caption_with_that_text(caption):
    caption.show("Opening the file menu", 300, 300)
    assert caption.window.isVisible()
    items = text_items(caption)
    assert len(items) == 1
    assert items[0].property("text") == "Opening the file menu"


def test_second_message_replaces_the_first(caption):
    caption.show("first", 300, 300)
    caption.show("second", 400, 320)
    items = text_items(caption)
    assert len(items) == 1
    assert items[0].property("text") == "second"
    assert caption.window.isVisible()


def test_clear_hides_the_caption(caption):
    caption.show("hello", 300, 300)
    caption.clear()
    assert not caption.window.isVisible()
    assert text_items(caption)[0].property("text") == ""


def test_clear_without_a_caption_does_nothing(caption):
    caption.clear()
    assert not caption.window.isVisible()


def test_empty_text_is_rejected(caption):
    with pytest.raises(ValueError, match="empty"):
        caption.show("", 300, 300)


def test_point_off_every_screen_is_rejected(caption):
    with pytest.raises(ValueError, match="no screen"):
        caption.show("hello", -50000, -50000)


def test_caption_sits_beside_the_point_without_covering_it(caption):
    caption.show("Clicking Save", 300, 300)
    rect = rect_of(caption)
    assert not rect.contains(QPoint(300, 300))
    assert rect.left() >= 300 + CURSOR_OFFSET


def test_long_text_wraps_in_full_within_the_notice_width(caption):
    short_height = None
    caption.show("Clicking Save", 300, 300)
    short_height = caption.window.height()

    caption.show(LONG_TEXT, 300, 300)

    label = text_items(caption)[0]
    assert label.property("text") == LONG_TEXT
    assert label.property("truncated") is False
    assert label.property("lineCount") > 2
    assert caption.window.width() <= 320
    assert caption.window.height() > short_height


def test_a_long_caption_near_each_corner_stays_on_the_screen(caption):
    screen = QGuiApplication.primaryScreen().geometry()
    corners = [
        (screen.left(), screen.top()),
        (screen.right(), screen.top()),
        (screen.left(), screen.bottom()),
        (screen.right(), screen.bottom()),
    ]
    for x, y in corners:
        caption.show(LONG_TEXT, x, y)
        rect = rect_of(caption)
        assert screen.contains(rect)
        assert not rect.contains(QPoint(x, y))


@pytest.mark.parametrize(
    ("point", "expected_side"),
    [
        (QPoint(500, 300), "right-below"),
        (QPoint(980, 300), "left-below"),
        (QPoint(500, 690), "right-above"),
        (QPoint(990, 695), "left-above"),
    ],
)
def test_placement_flips_near_edges_and_never_covers_the_point(point, expected_side):
    position = place_caption(point, *SIZE, SCREEN)
    rect = QRect(position, QRect(0, 0, *SIZE).size())
    assert not rect.contains(point)
    assert SCREEN.contains(rect)
    assert ("right" in expected_side) == (rect.left() > point.x())
    assert ("below" in expected_side) == (rect.top() > point.y())


@pytest.mark.parametrize(
    "point",
    [
        QPoint(0, 0),
        QPoint(999, 0),
        QPoint(0, 699),
        QPoint(999, 699),
        QPoint(500, 0),
        QPoint(0, 350),
    ],
)
def test_placement_stays_inside_the_screen_margin(point):
    position = place_caption(point, *SIZE, SCREEN)
    assert position.x() >= SCREEN.left() + SCREEN_MARGIN
    assert position.y() >= SCREEN.top() + SCREEN_MARGIN
    assert position.x() + SIZE[0] <= SCREEN.right() - SCREEN_MARGIN
    assert position.y() + SIZE[1] <= SCREEN.bottom() - SCREEN_MARGIN


def test_caption_near_each_screen_edge_stays_on_the_screen(caption):
    screen = QGuiApplication.primaryScreen().geometry()
    corners = [
        (screen.left(), screen.top()),
        (screen.right(), screen.top()),
        (screen.left(), screen.bottom()),
        (screen.right(), screen.bottom()),
        (screen.center().x(), screen.top()),
        (screen.center().x(), screen.bottom()),
        (screen.left(), screen.center().y()),
        (screen.right(), screen.center().y()),
    ]
    for x, y in corners:
        caption.show("Dragging the slider to 40", x, y)
        rect = rect_of(caption)
        assert screen.contains(rect)
        assert not rect.contains(QPoint(x, y))


def test_render_captions_near_screen_edges(qapp, caption):
    RENDER_DIRECTORY.mkdir(parents=True, exist_ok=True)
    screen = QGuiApplication.primaryScreen().geometry()
    inset = 6
    short_text = "Clicking the Save button in the toolbar"
    spots = {
        "top-left": (screen.left() + inset, screen.top() + inset, short_text),
        "top": (screen.center().x(), screen.top() + inset, short_text),
        "top-right": (screen.right() - inset, screen.top() + inset, short_text),
        "left": (screen.left() + inset, screen.center().y(), short_text),
        "center": (screen.center().x(), screen.center().y(), short_text),
        "right": (screen.right() - inset, screen.center().y(), short_text),
        "bottom-left": (screen.left() + inset, screen.bottom() - inset, short_text),
        "bottom": (screen.center().x(), screen.bottom() - inset, short_text),
        "bottom-right": (screen.right() - inset, screen.bottom() - inset, short_text),
        "bottom-right-long": (screen.right() - inset, screen.bottom() - inset, LONG_TEXT),
        "top-left-long": (screen.left() + inset, screen.top() + inset, LONG_TEXT),
    }
    for name, (x, y, message) in spots.items():
        caption.show(message, x, y)
        qapp.processEvents()
        grabbed = caption.window.grabWindow()
        assert not grabbed.isNull()
        scene = QImage(screen.size(), QImage.Format.Format_ARGB32)
        scene.fill(QColor("#7a8ba3"))
        painter = QPainter(scene)
        painter.drawImage(caption.window.position(), grabbed)
        painter.setPen(QColor("#ff3b30"))
        painter.drawEllipse(QPoint(x, y), 4, 4)
        painter.end()
        assert scene.save(str(RENDER_DIRECTORY / f"{name}.png"))
