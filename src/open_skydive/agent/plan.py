import json
from dataclasses import dataclass, field
from enum import StrEnum

from open_skydive.agent.reply import (
    DesktopAction,
    Edit,
    PlanItem,
    Reply,
    ReplyError,
    Submit,
    action_ids,
    proposed_actions,
)


class Resolution(StrEnum):
    ACCEPT = "accepted"
    COVERED = "already_covered"
    RECONCILE = "reconcile"
    REFUSED = "refused"


@dataclass(frozen=True)
class Snapshot:
    batch: int
    revision: int
    items: dict[str, PlanItem]
    actions: dict[str, DesktopAction]


@dataclass(frozen=True)
class Conflict:
    call_id: int
    seq: int
    base: Snapshot
    reply: Reply

    def describe(self) -> str:
        return f"Call {self.call_id} through instruction {self.seq}: {self.reply.model_dump_json(by_alias=True)}"


@dataclass
class Plan:
    batch: int = 0
    closed_batch: int = 0
    revision: int = 0
    items: dict[str, PlanItem] = field(default_factory=dict)
    actions: dict[str, DesktopAction] = field(default_factory=dict)
    sent: set[str] = field(default_factory=set)
    latest: dict[str, int] = field(default_factory=dict)
    progress: dict[str, str] = field(default_factory=dict)

    def close_batch(self) -> None:
        self.batch += 1
        self.closed_batch = self.batch

    def snapshot(self) -> Snapshot:
        return Snapshot(self.batch, self.revision, self.items.copy(), self.actions.copy())

    def describe(self) -> str:
        return json.dumps(
            {
                "revision": self.revision,
                "accepted_plan": [item.model_dump() for item in self.items.values()],
                "actions": [
                    {"action": action.model_dump(), "progress": self.progress[key]}
                    for key, action in self.actions.items()
                ],
            }
        )

    def validate(self, reply: Reply, base: Snapshot, seq: int) -> None:
        items = base.items if reply.plan is None else {item.id: item for item in reply.plan}
        if reply.plan and base.items.keys() - items.keys():
            raise ReplyError("Send the complete plan with the existing item ids.")
        if proposed_actions(reply) and not items:
            raise ReplyError("Send the complete plan before the first actions.")
        sources = {str(i) for i in range(1, seq + 1)}
        for item in items.values():
            if not sources.issuperset(item.instruction_ids):
                raise ReplyError(f"Unknown source instruction for {item.id}")
        self._validate_actions(reply, items)

    def _validate_actions(self, reply: Reply, items: dict[str, PlanItem]) -> None:
        for action in proposed_actions(reply):
            if action.plan_item_id not in items:
                raise ReplyError(f"Unknown plan_item_id {action.plan_item_id}")
            if items[action.plan_item_id].done:
                raise ReplyError("An action cannot target a verified outcome.")

    def unresolved(self, conflicts: list[Conflict]) -> list[Conflict]:
        return [c for c in conflicts if self.resolve(c.reply, c.base, c.seq) != Resolution.COVERED]

    def resolve(self, reply: Reply, base: Snapshot, seq: int) -> Resolution:
        self.validate(reply, base, seq)
        if self.revision == base.revision:
            return Resolution.ACCEPT
        if isinstance(reply, Edit) and (base.batch != self.batch or reply.remove):
            return Resolution.RECONCILE
        proposed = {item.id: item for item in reply.plan or []}
        targets = {a.plan_item_id for a in proposed_actions(reply) if a.plan_item_id}
        changed = {key for key, item in proposed.items() if item != base.items.get(key)}
        touched = targets | changed
        if not touched or touched - self.items.keys():
            return Resolution.RECONCILE
        if all(
            self.latest[key] > seq or self.items[key] == proposed.get(key) for key in touched
        ) and self._covered(reply, seq):
            return Resolution.COVERED
        if self._overlaps(base, touched):
            return Resolution.RECONCILE
        return Resolution.ACCEPT

    def _overlaps(self, base: Snapshot, touched: set[str]) -> bool:
        if any(self.items[key] != base.items.get(key) for key in touched):
            return True
        return any(
            action.plan_item_id in touched and action != base.actions.get(key)
            for key, action in self.actions.items()
        )

    def _covered(self, reply: Reply, seq: int) -> bool:
        return all(
            self.actions.get(action.id) == action
            or self.latest.get(action.plan_item_id or "", 0) > seq
            for action in proposed_actions(reply)
        )

    def accept(self, reply: Reply, base: Snapshot, seq: int) -> None:
        if isinstance(reply, Submit):
            self.batch += 1
        if reply.plan is not None:
            self._merge(reply.plan, base, seq)
        if isinstance(reply, Edit):
            for key in reply.remove:
                self.progress[key] = "removed"
        self._record_actions(proposed_actions(reply), seq)
        if changes_plan(reply):
            self.revision += 1

    def _record_actions(self, actions: list[DesktopAction], seq: int) -> None:
        self.sent.update(action_ids(actions))
        for action in actions:
            self.actions[action.id] = action
            self.progress[action.id] = "submitted"
            assert action.plan_item_id is not None
            self.latest[action.plan_item_id] = seq

    def _merge(self, items: list[PlanItem], base: Snapshot, seq: int) -> None:
        for item in items:
            if item != base.items.get(item.id):
                self.items[item.id] = item
                self.latest[item.id] = seq

    def verify(self, reply: Reply) -> None:
        items = reply.plan or list(self.items.values())
        unfinished = [item.id for item in items if not item.done]
        if unfinished:
            raise ReplyError(f"These plan items are not done: {', '.join(unfinished)}")

    def step_problem(
        self, reply: Submit | Edit, pending: tuple[str, ...], held: str | None, *, running: bool
    ) -> str | None:
        used = [i for i in action_ids(proposed_actions(reply)) if i in self.sent]
        if isinstance(reply, Submit):
            return self._submit_problem(used, held, running=running)
        return self._edit_problem([*used, *reply.remove], pending, held)

    @staticmethod
    def _submit_problem(used: list[str], held: str | None, *, running: bool) -> str | None:
        if held is not None:
            return (
                f"Nothing was sent: a batch is held at {held}. "
                "Use edit to rewrite or remove it, or stop_batch."
            )
        if running:
            return "Nothing was sent: a batch is running. Use edit to add steps."
        if used:
            return f"Nothing was sent: these ids were used before: {', '.join(used)}. Use new ids."
        return None

    @staticmethod
    def _edit_problem(used: list[str], pending: tuple[str, ...], held: str | None) -> str | None:
        editable = {*pending, held}
        started = [i for i in used if i not in editable]
        if started:
            return (
                f"Nothing was sent: these steps already started or ended: {', '.join(started)}. "
                "Send them again with new ids."
            )
        return None


def changes_plan(reply: Reply) -> bool:
    return isinstance(reply, Submit | Edit) or reply.plan is not None
