from types import SimpleNamespace

import pytest

from open_skydive.agent.calls import Call, check_to_supersede
from open_skydive.agent.plan import Plan

ACTION = object()
WAITING = SimpleNamespace(done=lambda: False)
ANSWERED = SimpleNamespace(done=lambda: True)


def call(id, **changes):
    made = Call(
        id, 1, Plan().snapshot(), SimpleNamespace(running=True), "", [], 0, False, None, False
    )
    made.future = WAITING
    for name, value in changes.items():
        setattr(made, name, value)
    return made


def test_the_newest_progress_check_gives_way_to_speech():
    assert check_to_supersede([call(1), call(2), call(3, for_speech=True)]).id == 2


def test_a_reconcile_gives_way_only_when_no_plain_check_is_open():
    assert check_to_supersede([call(1), call(2, conflicts=["reconcile"])]).id == 1
    assert check_to_supersede([call(2, conflicts=["reconcile"])]).id == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"for_speech": True},
        {"taken": {"a": ACTION}},
        {"owed": True},
        {"superseded": True},
        {"future": ANSWERED},
    ],
)
def test_a_call_that_carries_work_or_has_its_answer_never_gives_way(changes):
    assert check_to_supersede([call(1, **changes)]) is None
