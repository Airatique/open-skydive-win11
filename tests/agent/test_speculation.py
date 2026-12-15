import asyncio
import functools
import json

import httpx
import pytest

from open_skydive.agent.conversation import Conversation
from open_skydive.agent.model import Model, ModelReply
from open_skydive.agent.reply import load_prompt, reply_schema
from open_skydive.agent.speculation import DraftContext, Speculation, words_of
from open_skydive.settings import Settings

STATE = "batch: none running\nframe: 100x100 pixels"
JPEG = b"\xff\xd8screen-one"
KEY = "screen-one"
OTHER_KEY = "screen-two"
WAIT_S = 5
INTERVAL_MS = 20
INTERVAL_S = INTERVAL_MS / 1000
MIN_WORDS = 3
SETTLE_S = 0.04


def run_async(test):
    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


def submit_reply(step_id: str) -> str:
    action = {"id": step_id, "tool": "pointer", "instruction": 'Click the "Notes" icon'}
    return json.dumps({"kind": "submit", "actions": [action]})


def reply_of(action_id):
    return ModelReply(submit_reply(action_id), ())


def responses_payload(text):
    message = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }
    return {"status": "completed", "output": [message]}


class ScriptedEndpoint:
    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.arrived: list[asyncio.Event] = []
        self.gates: dict[int, asyncio.Event] = {}
        self.replies: dict[int, str] = {}
        self.completed: list[int] = []

    def hold(self, index: int) -> asyncio.Event:
        gate = asyncio.Event()
        self.gates[index] = gate
        return gate

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        index = len(self.bodies)
        self.bodies.append(json.loads(request.content))
        self.arrived.append(asyncio.Event())
        self.arrived[index].set()
        if index in self.gates:
            await asyncio.wait_for(self.gates[index].wait(), WAIT_S)
        self.completed.append(index)
        text = self.replies.get(index, submit_reply(f"s{index}"))
        event = {"type": "response.completed", "response": responses_payload(text)}
        return httpx.Response(200, text=f"data: {json.dumps(event)}\n\n")

    async def wait_for_request(self, index: int) -> None:
        deadline = asyncio.get_running_loop().time() + WAIT_S
        while len(self.arrived) <= index:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.005)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Harness:
    def __init__(self, record) -> None:
        self.endpoint = ScriptedEndpoint()
        self.clock = Clock()
        settings = Settings(
            _env_file=None,
            openai_base_url="http://gateway.test/v1",
            openai_api_key="sk-test",
            openai_model="alias-a",
            openai_model_params={},
            dexter_server_url="ws://dexter.test",
            speech_model="mlx-community/parakeet-tdt-0.6b-v2",
            listen_shortcut="alt_r",
            snapshot_interval_ms=300,
            pause_snapshot_ms=90,
            correction_pause_ms=150,
            complete_pause_ms=200,
            uncertain_pause_ms=400,
            end_pause_ms=700,
            draft_min_words=MIN_WORDS,
            draft_interval_ms=INTERVAL_MS,
            observe_wait_ms=50,
            sessions_dir="tmp/sessions",
            session_idle_s=300,
        )
        self.model = Model(settings, record, transport=httpx.MockTransport(self.endpoint))
        self.speculation = Speculation(self.model, settings.timings, self.clock)
        self.original = Conversation(load_prompt(), reply_schema())
        self.original.add_user("earlier request", None)
        self.forks: list[Conversation] = []

    def context(self, key: str = KEY) -> DraftContext:
        fork = self.original.fork()
        self.forks.append(fork)
        return DraftContext(fork, STATE, JPEG, key)

    def offer(self, text: str, key: str = KEY, active: bool = False) -> None:
        self.speculation.offer(text, self.context(key), active=active)

    async def wait_past_interval(self) -> None:
        self.clock.now += INTERVAL_S * 3
        await asyncio.sleep(INTERVAL_S * 3)


@pytest.fixture
def harness(task_record):
    return Harness(task_record)


@run_async
async def test_fewer_than_the_minimum_words_starts_nothing_when_not_active(harness):
    harness.offer("open the")
    await harness.wait_past_interval()

    assert harness.endpoint.bodies == []
    assert await harness.speculation.claim("open the", KEY) is None


@run_async
async def test_the_minimum_words_start_a_draft_when_not_active(harness):
    harness.offer("open the notes")

    assert await harness.speculation.claim("open the notes", KEY) == reply_of("s0")


@run_async
async def test_one_word_starts_a_draft_when_active(harness):
    harness.offer("green", active=True)

    assert await harness.speculation.claim("green", KEY) == reply_of("s0")
    assert len(harness.endpoint.bodies) == 1


@run_async
async def test_the_draft_request_holds_the_words_the_state_and_the_screenshot(harness):
    harness.offer("open the notes app")
    await harness.speculation.claim("open the notes app", KEY)

    messages = harness.endpoint.bodies[0]["input"]
    last = messages[-1]["content"]
    assert "open the notes app" in last[0]["text"]
    assert STATE in last[0]["text"]
    assert last[1]["type"] == "input_image"
    assert [m["role"] for m in messages] == ["system", "user", "user"]


@run_async
async def test_a_matching_claim_returns_the_reply_without_a_second_request(harness):
    harness.offer("Open the notes app")

    reply = await harness.speculation.claim("open the notes app.", KEY)

    assert reply == reply_of("s0")
    assert len(harness.endpoint.bodies) == 1


@run_async
async def test_the_same_words_and_key_do_nothing(harness):
    harness.offer("open the notes app")
    await harness.wait_past_interval()
    harness.offer("Open the notes app!")
    await harness.wait_past_interval()
    await harness.speculation.claim("open the notes app", KEY)

    assert len(harness.endpoint.bodies) == 1


@run_async
async def test_the_same_words_with_a_new_key_start_a_new_draft(harness):
    harness.offer("open the notes app")
    await harness.wait_past_interval()
    harness.offer("open the notes app", OTHER_KEY)

    assert await harness.speculation.claim("open the notes app", OTHER_KEY) == reply_of("s1")
    assert len(harness.endpoint.bodies) == 2


@run_async
async def test_an_offer_inside_the_interval_waits_and_starts_by_itself(harness):
    harness.offer("open the notes")
    harness.offer("open the notes app")
    await harness.endpoint.wait_for_request(0)

    assert len(harness.endpoint.bodies) == 1
    await harness.endpoint.wait_for_request(1)
    assert "open the notes app" in harness.endpoint.bodies[1]["input"][-1]["content"][0]["text"]


@run_async
async def test_a_newer_offer_replaces_the_waiting_one(harness):
    harness.offer("open the notes")
    harness.offer("open the notes app")
    harness.offer("open the notes app now")
    await harness.wait_past_interval()

    assert len(harness.endpoint.bodies) == 2
    last = harness.endpoint.bodies[1]["input"][-1]["content"][0]["text"]
    assert "open the notes app now" in last


@run_async
async def test_a_request_starts_at_once_when_the_interval_has_passed(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes")
    await harness.endpoint.wait_for_request(0)
    harness.clock.now += INTERVAL_S + 0.001

    harness.offer("open the notes app")
    gate.set()

    assert harness.speculation._timer is None
    await harness.endpoint.wait_for_request(1)


@run_async
async def test_starting_a_draft_cancels_the_previous_one(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes")
    await harness.endpoint.wait_for_request(0)
    harness.clock.now += INTERVAL_S + 0.001

    harness.offer("open the notes app")
    gate.set()
    reply = await harness.speculation.claim("open the notes app", KEY)

    assert reply == reply_of("s1")
    assert 0 not in harness.endpoint.completed


@run_async
async def test_a_claim_waits_for_a_draft_that_still_runs(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes app")
    await harness.endpoint.wait_for_request(0)
    asyncio.get_running_loop().call_later(0.05, gate.set)

    assert await harness.speculation.claim("open the notes app", KEY) == reply_of("s0")
    assert len(harness.endpoint.bodies) == 1


@run_async
async def test_different_words_return_none_and_cancel_the_draft(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes")
    await harness.endpoint.wait_for_request(0)

    reply = await harness.speculation.claim("open the notes app and type hello", KEY)

    assert reply is None
    gate.set()
    await asyncio.sleep(SETTLE_S)
    assert harness.endpoint.completed == []


@run_async
async def test_a_different_key_returns_none_and_cancels_the_draft(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes app")
    await harness.endpoint.wait_for_request(0)

    reply = await harness.speculation.claim("open the notes app", OTHER_KEY)

    assert reply is None
    gate.set()
    await asyncio.sleep(SETTLE_S)
    assert harness.endpoint.completed == []


@run_async
async def test_a_claim_takes_the_draft_once(harness):
    harness.offer("open the notes app")
    await harness.speculation.claim("open the notes app", KEY)

    assert await harness.speculation.claim("open the notes app", KEY) is None


@run_async
async def test_a_claim_clears_the_waiting_draft(harness):
    harness.offer("open the notes")
    harness.offer("open the notes app")

    await harness.speculation.claim("open the notes", KEY)
    await harness.wait_past_interval()

    assert len(harness.endpoint.bodies) == 1


@run_async
async def test_a_draft_adds_to_the_fork_and_never_to_the_original(harness):
    before = harness.original.messages(STATE, JPEG)
    harness.offer("open the notes app")
    await harness.speculation.claim("open the notes app", KEY)

    assert harness.original.messages(STATE, JPEG) == before
    fork_last = harness.forks[0].messages(STATE, JPEG)[-1]["content"][0]["text"]
    assert "open the notes app" in fork_last


@run_async
async def test_an_invalid_model_reply_makes_the_claim_return_none(harness):
    harness.endpoint.replies[0] = "not json"
    harness.offer("open the notes app")

    assert await harness.speculation.claim("open the notes app", KEY) is None
    assert harness.speculation.last_error is not None


@run_async
async def test_a_failing_endpoint_makes_the_claim_return_none(harness):
    async def broken(request):
        return httpx.Response(500, text="boom")

    harness.model._client = httpx.AsyncClient(transport=httpx.MockTransport(broken))
    harness.offer("open the notes app")

    assert await harness.speculation.claim("open the notes app", KEY) is None
    assert harness.speculation.last_error is not None


@run_async
async def test_a_cancelled_claim_cancels_the_draft(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes app")
    await harness.endpoint.wait_for_request(0)

    claim = asyncio.ensure_future(harness.speculation.claim("open the notes app", KEY))
    await asyncio.sleep(0.05)
    claim.cancel()
    with pytest.raises(asyncio.CancelledError):
        await claim

    gate.set()
    await asyncio.sleep(SETTLE_S)
    assert harness.endpoint.completed == []


@run_async
async def test_discard_cancels_the_draft_the_waiting_offer_and_the_timer(harness):
    gate = harness.endpoint.hold(0)
    harness.offer("open the notes")
    await harness.endpoint.wait_for_request(0)
    harness.offer("open the notes app")

    harness.speculation.discard()
    gate.set()
    await harness.wait_past_interval()

    assert harness.endpoint.completed == []
    assert len(harness.endpoint.bodies) == 1
    assert await harness.speculation.claim("open the notes", KEY) is None


def test_words_are_compared_without_case_or_punctuation():
    assert words_of("Open the Notes, app!") == ("open", "the", "notes", "app")
