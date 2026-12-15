import json
from dataclasses import dataclass, field
from enum import StrEnum

from open_skydive.agent.reply import (
    DesktopAction,
    Edit,
    PlanItem,
    Reply,
    ReplyError,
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
    revision: int
    items: dict[str, PlanItem]
    actions: dict[str, DesktopAction]


@dataclass
class Plan:
    revision: int = 0
    items: dict[str, PlanItem] = field(default_factory=dict)
    actions: dict[str, DesktopAction] = field(default_factory=dict)
    sent: set[str] = field(default_factory=set)
    latest: dict[str, int] = field(default_factory=dict)
    progress: dict[str, str] = field(default_factory=dict)

    def snapshot(self) -> Snapshot:
        return Snapshot(self.revision, self.items.copy(), self.actions.copy())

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
        if proposed_actions(reply) and not items:
            raise ReplyError("Send the complete plan before the first actions.")
        sources = {str(i) for i in range(1, seq + 1)}
        for item in items.values():
            if not sources.issuperset(item.instruction_ids):
                raise ReplyError(f"Unknown source instruction for {item.id}")
        for action in proposed_actions(reply):
            if action.plan_item_id not in items:
                raise ReplyError(f"Unknown plan_item_id {action.plan_item_id}")

    def resolve(self, reply: Reply, base: Snapshot, seq: int) -> Resolution:
        self.validate(reply, base, seq)
        if self.revision == base.revision:
            return Resolution.ACCEPT
        proposed = {item.id: item for item in reply.plan or []}
        targets = {a.plan_item_id for a in proposed_actions(reply) if a.plan_item_id}
        changed = {key for key, item in proposed.items() if item != base.items.get(key)}
        touched = targets | changed
        if not touched or touched - self.items.keys():
            return Resolution.RECONCILE
        if all(self.latest.get(key, 0) > seq for key in touched):
            return Resolution.COVERED
        if self._overlaps(base, touched):
            return self._compare(proposed, touched)
        return Resolution.ACCEPT

    def _overlaps(self, base: Snapshot, touched: set[str]) -> bool:
        if any(self.items[key] != base.items.get(key) for key in touched):
            return True
        return any(
            action.plan_item_id in touched and action != base.actions.get(key)
            for key, action in self.actions.items()
        )

    def _compare(self, proposed: dict[str, PlanItem], touched: set[str]) -> Resolution:
        if all(proposed.get(key) == self.items[key] for key in touched):
            return Resolution.COVERED
        return Resolution.RECONCILE

    def accept(self, reply: Reply, base: Snapshot, seq: int) -> None:
        if reply.plan is not None:
            self._merge(reply.plan, base, seq)
        if isinstance(reply, Edit):
            for key in reply.remove:
                self.progress[key] = "removed"
        actions = proposed_actions(reply)
        self.sent.update(action_ids(actions))
        for action in actions:
            self.actions[action.id] = action
            self.progress[action.id] = "submitted"
            assert action.plan_item_id is not None
            self.latest[action.plan_item_id] = seq
        self.revision += 1

    def _merge(self, items: list[PlanItem], base: Snapshot, seq: int) -> None:
        if self.revision == base.revision:
            self.items = {}
        for item in items:
            if self.revision == base.revision or item != base.items.get(item.id):
                self.items[item.id] = item
                self.latest[item.id] = seq

    def verify(self, reply: Reply, seq: int) -> None:
        items = reply.plan or list(self.items.values())
        sources = {source for item in items for source in item.instruction_ids}
        if not all(item.done for item in items) or len(sources) != seq:
            raise ReplyError("Verify all instructions and mark the complete plan done.")
