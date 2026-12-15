from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from open_skydive.desktop import BatchStep, Observation

PHASE_KINDS = frozenset({"thinking", "acting", "waiting"})
PHASE_RESET_KINDS = frozenset({"question", "answer_accepted"})


@dataclass(frozen=True)
class TaskEvent:
    kind: Literal[
        "notice",
        "say",
        "thinking",
        "acting",
        "waiting",
        "question",
        "answer_accepted",
        "finish",
        "stop",
        "error",
        "steps",
    ]
    text: str
    question_id: str | None = None
    choices: tuple[str, ...] = ()
    steps: tuple[BatchStep, ...] = ()
    confirm: bool = False


class PhaseFilter:
    def __init__(self) -> None:
        self._phase: str | None = None

    def admit(self, event: TaskEvent) -> bool:
        if event.kind in PHASE_KINDS:
            if event.kind == self._phase:
                return False
            self._phase = event.kind
        elif event.kind in PHASE_RESET_KINDS:
            self._phase = None
        return True


class PointerNotices:
    def __init__(self) -> None:
        self._told = False
        self._lock = Lock()

    def claim(self) -> bool:
        with self._lock:
            told, self._told = self._told, True
        return not told

    def event_for(self, observation: Observation) -> TaskEvent | None:
        if observation.pointer_ready:
            with self._lock:
                self._told = False
            return None
        problem = observation.pointer_problem
        if problem is None or not self.claim():
            return None
        return TaskEvent("notice", problem.text)
