from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from open_skydive.desktop import BatchStep, PointerProblem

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
        self._shown: PointerProblem | None = None

    def event_for(self, problem: PointerProblem | None) -> TaskEvent | None:
        shown, self._shown = self._shown, problem
        if problem is None or (shown is not None and shown.phase is problem.phase):
            return None
        return TaskEvent("notice", problem.text)
