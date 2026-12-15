import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from open_skydive.agent.conversation import Conversation
from open_skydive.agent.model import Model, ModelError, ModelReply, Purpose
from open_skydive.agent.reply import ReplyError, parse_reply
from open_skydive.settings import Timings

MIN_ACTIVE_DRAFT_WORDS = 1
MS_PER_S = 1000

WORD_PATTERN = re.compile(r"[\w']+")


@dataclass(frozen=True)
class DraftContext:
    conversation: Conversation
    state: str
    jpeg: bytes
    key: str


@dataclass(frozen=True)
class _Offer:
    text: str
    context: DraftContext


@dataclass(eq=False)
class _Draft:
    words: tuple[str, ...]
    key: str
    task: asyncio.Task[ModelReply]

    def matches(self, words: tuple[str, ...], key: str) -> bool:
        return self.words == words and self.key == key


def words_of(text: str) -> tuple[str, ...]:
    return tuple(WORD_PATTERN.findall(text.lower()))


class Speculation:
    def __init__(
        self,
        model: Model,
        timings: Timings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._min_words = timings.draft_min_words
        self._interval_s = timings.draft_interval_ms / MS_PER_S
        self._clock = clock
        self._current: _Draft | None = None
        self._waiting: _Offer | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._last_start: float | None = None
        self.last_error: BaseException | None = None

    def offer(self, text: str, context: DraftContext, *, active: bool) -> None:
        words = words_of(text)
        minimum = MIN_ACTIVE_DRAFT_WORDS if active else self._min_words
        if len(words) < minimum:
            return
        if self._current is not None and self._current.matches(words, context.key):
            self._clear_waiting()
            return
        wait_s = self._seconds_until_start()
        if wait_s <= 0:
            self._clear_waiting()
            self._start(_Offer(text, context))
            return
        self._waiting = _Offer(text, context)
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(wait_s, self._start_waiting)

    async def claim(self, text: str, key: str) -> ModelReply | None:
        draft = self._current
        self._current = None
        self._clear_waiting()
        if draft is None:
            return None
        if not draft.matches(words_of(text), key):
            draft.task.cancel()
            return None
        try:
            return await draft.task
        except (ModelError, ReplyError):
            return None

    def discard(self) -> None:
        self._clear_waiting()
        if self._current is not None:
            self._current.task.cancel()
            self._current = None

    def _seconds_until_start(self) -> float:
        if self._last_start is None:
            return 0
        return self._interval_s - (self._clock() - self._last_start)

    def _clear_waiting(self) -> None:
        self._waiting = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _start_waiting(self) -> None:
        offer = self._waiting
        self._clear_waiting()
        if offer is not None:
            self._start(offer)

    def _start(self, offer: _Offer) -> None:
        if self._current is not None:
            self._current.task.cancel()
        task = asyncio.create_task(self._draft(offer))
        task.add_done_callback(self._record_failure)
        self._current = _Draft(words_of(offer.text), offer.context.key, task)
        self._last_start = self._clock()

    def _record_failure(self, task: asyncio.Task[ModelReply]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self.last_error = error

    async def _draft(self, offer: _Offer) -> ModelReply:
        context = offer.context
        context.conversation.add_user(offer.text, None)
        reply = await self._model.complete(
            context.conversation.messages(context.state, context.jpeg), Purpose.DRAFT
        )
        parse_reply(reply.text)
        return reply
