from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import SIGNAL, QElapsedTimer, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QWindow
from PySide6.QtQml import QQmlComponent, QQmlEngine

from open_skydive.panel.hover import InactiveHover

if TYPE_CHECKING:
    from open_skydive.desktop import BatchStep

QML_DIRECTORY = Path(__file__).resolve().parent
NOTICE_LIFETIME_MS = 8000
ENDED_STEP_LIFETIME_MS = 3000
ENDED_STEP_STATES = frozenset({"done", "failed", "stopped"})


class VoiceState(StrEnum):
    OFF = "off"
    LISTENING = "listening"
    HEARING = "hearing"
    TRANSCRIBING = "transcribing"


class WorkState(StrEnum):
    NONE = "none"
    THINKING = "thinking"
    ACTING = "acting"
    ASKING = "asking"
    STOPPING = "stopping"
    DONE = "done"
    ERROR = "error"


class Panel(QObject):
    submitted = Signal(str)
    choice_picked = Signal(int)
    toggle_requested = Signal()
    stop_requested = Signal()
    quit_requested = Signal()
    typing_changed = Signal(bool)

    def __init__(self, ended_step_lifetime_ms: int = ENDED_STEP_LIFETIME_MS) -> None:
        super().__init__()
        self._ended_step_lifetime_ms = ended_step_lifetime_ms
        self._steps: list[BatchStep] = []
        self._ended_at: dict[str, int] = {}
        self._clock = QElapsedTimer()
        self._clock.start()
        self._step_expiry = QTimer(self)
        self._step_expiry.setSingleShot(True)
        self._step_expiry.timeout.connect(self._publish_steps)
        engine = QQmlEngine(self)
        self._input = self._load(engine, "Input.qml")
        self._notices_root = self._load(engine, "Notifications.qml")
        QObject.setParent(engine, None)
        QObject.setParent(engine, self)
        self._engine: QQmlEngine | None = engine
        self._notices: list[str] = []
        self._hover = InactiveHover([self._input, self._notices_root], self)
        QObject.connect(self._input, SIGNAL("submitted(QString)"), self._forward_submitted)
        QObject.connect(self._input, SIGNAL("choicePicked(int)"), self._forward_choice)
        QObject.connect(self._input, SIGNAL("toggleRequested()"), self._forward_toggle)
        QObject.connect(self._input, SIGNAL("stopRequested()"), self._forward_stop)
        QObject.connect(self._input, SIGNAL("quitRequested()"), self._forward_quit)
        QObject.connect(self._input, SIGNAL("typingChanged()"), self._forward_typing)

    @property
    def input_window(self) -> QWindow:
        return self._input

    @property
    def notices_window(self) -> QWindow:
        return self._notices_root

    def show(self) -> None:
        self._input.setProperty("shown", True)
        self._notices_root.setProperty("shown", True)

    def set_voice(self, voice: VoiceState) -> None:
        self._input.setProperty("voice", voice.value)

    def set_work(self, work: WorkState) -> None:
        self._input.setProperty("work", work.value)

    def set_task(self, text: str) -> None:
        self._input.setProperty("task", text)

    def set_show_speech(self, shown: bool) -> None:  # noqa: FBT001
        self._input.setProperty("showSpeech", shown)

    def set_question(self, text: str, choices: list[str]) -> None:
        if not text and choices:
            raise ValueError("choices need a question text")
        self._input.setProperty("questionText", text)
        self._input.setProperty("choices", list(choices))

    def notify(self, text: str) -> None:
        self._notices.append(text)
        self._publish_notices()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._expire_oldest_notice)
        timer.timeout.connect(timer.deleteLater)
        timer.start(NOTICE_LIFETIME_MS)

    def set_running(self, active: bool) -> None:  # noqa: FBT001
        self._input.setProperty("running", active)
        if not active:
            self.set_steps([])

    def set_steps(self, steps: Sequence[BatchStep]) -> None:
        now = self._clock.elapsed()
        ended_at = {}
        for step in steps:
            if step.state in ENDED_STEP_STATES:
                ended_at[step.id] = self._ended_at.get(step.id, now)
        self._ended_at = ended_at
        self._steps = list(steps)
        self._publish_steps()

    def _publish_steps(self) -> None:
        now = self._clock.elapsed()
        expires = {
            step_id: at + self._ended_step_lifetime_ms for step_id, at in self._ended_at.items()
        }
        shown = [
            {"id": step.id, "label": step.label, "state": step.state}
            for step in self._steps
            if expires.get(step.id, now + 1) > now
        ]
        self._notices_root.setProperty("steps", shown)
        upcoming = [at - now for at in expires.values() if at > now]
        if upcoming:
            self._step_expiry.start(min(upcoming))
        else:
            self._step_expiry.stop()

    def set_show_steps(self, shown: bool) -> None:  # noqa: FBT001
        self._notices_root.setProperty("showSteps", shown)

    def set_model(self, text: str) -> None:
        self._input.setProperty("modelText", text)

    def close(self) -> None:
        if self._engine is None:
            return
        shiboken6.delete(self._hover)
        for timer in self.findChildren(QTimer):
            timer.stop()
            shiboken6.delete(timer)
        for window in (self._input, self._notices_root):
            window.hide()
            shiboken6.delete(window)
        shiboken6.delete(self._engine)
        self._engine = None

    def _load(self, engine: QQmlEngine, name: str) -> QWindow:
        component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML_DIRECTORY / name)))
        window = component.create()
        if not isinstance(window, QWindow):
            raise RuntimeError(f"{name} failed to load: {component.errorString()}")
        QObject.setParent(window, self)
        return window

    @Slot(str)
    def _forward_submitted(self, text: str) -> None:
        self.submitted.emit(text)

    @Slot(int)
    def _forward_choice(self, index: int) -> None:
        self.choice_picked.emit(index)

    @Slot()
    def _forward_toggle(self) -> None:
        self.toggle_requested.emit()

    @Slot()
    def _forward_stop(self) -> None:
        self.stop_requested.emit()

    @Slot()
    def _forward_quit(self) -> None:
        self.quit_requested.emit()

    @Slot()
    def _forward_typing(self) -> None:
        self.typing_changed.emit(bool(self._input.property("typing")))

    @Slot()
    def _expire_oldest_notice(self) -> None:
        del self._notices[0]
        self._publish_notices()

    def _publish_notices(self) -> None:
        self._notices_root.setProperty("notices", list(self._notices))
