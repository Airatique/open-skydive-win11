import pytest

from open_skydive.agent.plan import Plan
from open_skydive.agent.reply import Finish, PlanItem, ReplyError


def item(item_id: str, sources: list[str], *, done: bool) -> PlanItem:
    return PlanItem(id=item_id, instruction_ids=sources, item=item_id, done=done)


def test_finish_needs_only_every_plan_item_done_and_not_every_message():
    plan = Plan()
    finish = Finish(
        kind="finish",
        text="Both boxes are labeled.",
        plan=[item("left", ["1", "2"], done=True), item("right", ["4"], done=True)],
    )

    plan.verify(finish)


def test_finish_names_the_plan_items_that_are_not_done():
    plan = Plan()
    finish = Finish(
        kind="finish",
        text="Done.",
        plan=[item("left", ["1"], done=True), item("right", ["2"], done=False)],
    )

    with pytest.raises(ReplyError, match="not done: right"):
        plan.verify(finish)
