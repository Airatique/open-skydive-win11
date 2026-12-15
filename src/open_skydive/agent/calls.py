from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from open_skydive.agent.plan import Resolution

if TYPE_CHECKING:
    from collections.abc import Iterable

    from open_skydive.agent.model import ModelReply
    from open_skydive.agent.plan import Conflict, Snapshot
    from open_skydive.agent.reply import DesktopAction, Submit
    from open_skydive.desktop import Observation

SUPERSEDED_NOTE = "A newer instruction took this request's place."


@dataclass
class Call:
    id: int
    seq: int
    base: Snapshot
    observation: Observation
    state: str
    messages: list[dict]
    feedback: int
    owed: bool
    conflicts: list[Conflict] | None
    for_speech: bool
    taken: dict[str, DesktopAction] = field(default_factory=dict)
    failure: str | None = None
    declined: bool = False
    superseded: bool = False
    future: asyncio.Task[ModelReply] | None = None

    resolution: Resolution = Resolution.REFUSED
    first_action: bool = False

    @property
    def fields(self) -> dict:
        return {"call_id": self.id, "instruction_seq": self.seq}

    @property
    def checking(self) -> bool:
        return self.observation.running

    @property
    def gives_way_to_speech(self) -> bool:
        if self.future is None or self.future.done():
            return False
        return not (self.for_speech or self.taken or self.owed or self.superseded)


@dataclass
class CallOutput:
    call: Call
    prefix: Submit | None = None
    handled: asyncio.Event = field(default_factory=asyncio.Event)


def check_to_supersede(calls: Iterable[Call]) -> Call | None:
    candidates = [call for call in calls if call.gives_way_to_speech]
    return max(candidates, key=lambda call: (not call.conflicts, call.id), default=None)
