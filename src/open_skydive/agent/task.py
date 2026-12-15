from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from dexter_client import StaleFrame, UserTookControl

from open_skydive.agent.conversation import Instruction
from open_skydive.agent.model import ModelError, Purpose, Verdict
from open_skydive.agent.reply import (
    Ask,
    Continue,
    Edit,
    Finish,
    ReplyError,
    Say,
    StopBatch,
    Submit,
    action_ids,
    closed_actions,
    parse_reply,
)
from open_skydive.agent.speculation import DraftContext
from open_skydive.desktop import ActionRefused, ApprovalStale
from open_skydive.session_record import EventKind

if TYPE_CHECKING:
    from open_skydive.agent.conversation import Conversation, Turn
    from open_skydive.agent.model import Model, ModelReply, TextHandler
    from open_skydive.agent.reply import DesktopAction
    from open_skydive.agent.speculation import Speculation
    from open_skydive.desktop import BatchStep, ConfirmRequest, Desktop, Observation
    from open_skydive.session_record import TaskRecord
    from open_skydive.settings import Timings

logger = logging.getLogger(__name__)

STALE_FRAME_NOTE = (
    "The display changed after you saw the frame. Nothing was sent. "
    "Look at the new frame and reply again."
)
FINISH_OVERTAKEN_NOTE = "The user sent a new message before your finish. The task goes on."
CONFIRM_CHOICES = ("Yes", "No")
CONFIRM_VERDICTS = (Verdict.APPROVE, Verdict.REJECT)
REST_SUFFIX = "-rest"
NO_WAIT_S = 0.0
MS_PER_S = 1000
KEY_SEPARATOR = "\0"


class Route(StrEnum):
    VERDICT = "verdict"
    SPOKEN_VERDICT = "spoken_verdict"
    ANSWER = "answer"
    INSTRUCTION = "instruction"
    CORRECTION = "correction"


@dataclass(frozen=True)
class TaskEvent:
    kind: Literal[
        "progress",
        "say",
        "thinking",
        "acting",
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


@dataclass(frozen=True)
class _Message:
    instruction: Instruction
    question_id: str | None


@dataclass(frozen=True)
class _Claim:
    text: str
    version: int


@dataclass(frozen=True)
class _Screen:
    state: str
    jpeg: bytes
    key: str


class _Additions:
    def __init__(self) -> None:
        self._reset()

    def add_instruction(self, instruction: Instruction, before: int, after: int) -> None:
        if not self._instructions:
            self._version_before = before
        self._instructions.append(instruction)
        self._version_after = after
        if instruction.corrects is not None:
            self._foreign = True

    def add_foreign(self) -> None:
        self._foreign = True

    def take_claim(self, version: int) -> _Claim | None:
        instructions, foreign = self._instructions, self._foreign
        before, after = self._version_before, self._version_after
        self._reset()
        if foreign or len(instructions) != 1 or version != after:
            return None
        return _Claim(instructions[0].text, before)

    def _reset(self) -> None:
        self._instructions = []
        self._version_before = 0
        self._version_after = 0
        self._foreign = False


def build_key(version: int, observation_key: str, carried: list[str]) -> str:
    parts = [str(version), observation_key, *carried]
    return hashlib.sha256(KEY_SEPARATOR.join(parts).encode()).hexdigest()


def report_lines(observation: Observation) -> list[str]:
    lines = [f"result: {line}" for line in observation.results]
    return lines + [f"refused: {line}" for line in observation.refusals]


def observation_fields(observation: Observation) -> dict:
    confirming = observation.confirming
    return {
        "running": observation.running,
        "pending": observation.pending,
        "held": observation.held,
        "results": observation.results,
        "refusals": observation.refusals,
        "steps": observation.steps,
        "confirming": None if confirming is None else confirming.question,
    }


def keep_outcome(request: asyncio.Future[ModelReply]) -> None:
    if not request.cancelled():
        request.exception()


@dataclass
class _Stream:
    observation: Observation
    taken: dict[str, DesktopAction]
    failure: str | None = None


@dataclass(frozen=True)
class _Confirm:
    question_id: str
    request: ConfirmRequest


class _Stopped(Exception):
    pass


class Task:
    def __init__(
        self,
        desktop: Desktop,
        model: Model,
        conversation: Conversation,
        speculation: Speculation,
        timings: Timings,
        record: TaskRecord,
        *,
        restore_focus: Callable[[], None] | None = None,
    ) -> None:
        self._desktop = desktop
        self._record = record
        self._observed: dict | None = None
        self._restore_focus = restore_focus
        self._speculation = speculation
        self._observe_wait_s = timings.observe_wait_ms / MS_PER_S
        self._confirm: _Confirm | None = None
        self._verdicts: list[tuple[Verdict, _Confirm]] = []
        self._verdict_answers: list[tuple[_Message, _Confirm]] = []
        self._picked: list[tuple[str, Verdict]] = []
        self._model = model
        self._conversation = conversation
        self._lock = threading.Lock()
        self._desktop_lock = threading.Lock()
        self._stopped = threading.Event()
        self._inbox: list[_Message] = []
        self._preview: str | None = None
        self._generation = 0
        self._routed_generation = 0
        self._additions = _Additions()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_signal = asyncio.Event()
        self._inbox_signal = asyncio.Event()
        self._events: asyncio.Queue[TaskEvent | None] = asyncio.Queue()
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._release: Future[None] | None = None
        self._opened = False
        self._ready = False
        self._ended = False
        self._intake_closed = False
        self._has_input = False
        self._input_unanswered = False
        self._owes_turn = False
        self._turn_was_owed = False
        self._steps: tuple[BatchStep, ...] = ()
        self._release_reported = False
        self._question: str | None = None
        self._sent_ids: set[str] = set()
        self._carried: list[str] = []
        self._compression: asyncio.Task[None] | None = None
        self._checking = False
        self._in_flight: list[str] = []
        self._stream: _Stream | None = None

    def send(self, instruction: Instruction, question_id: str | None) -> bool:
        with self._lock:
            if self._stopped.is_set() or self._intake_closed:
                return False
            self._inbox.append(_Message(instruction, question_id))
            self._generation += 1
            self._wake(self._inbox_signal)
            return True

    def decide_confirm(self, question_id: str, verdict: Verdict) -> bool:
        with self._lock:
            if self._stopped.is_set() or self._intake_closed:
                return False
            self._picked.append((question_id, verdict))
            self._generation += 1
            self._wake(self._inbox_signal)
            return True

    def preview(self, text: str) -> None:
        with self._lock:
            if self._stopped.is_set():
                return
            self._preview = text
            self._wake(self._inbox_signal)

    def discard_previews(self) -> None:
        with self._lock:
            self._preview = None
            loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._speculation.discard)

    def stop(self) -> None:
        with self._lock:
            if self._stopped.is_set():
                return
            self._stopped.set()
            self._wake(self._stop_signal)
        self._request_release(stop_batch=True)

    def hold_keyboard(self) -> None:
        self._desktop.hold_keyboard()

    def release_keyboard(self) -> None:
        self._desktop.release_keyboard()

    async def run(self) -> AsyncIterator[TaskEvent]:
        with self._lock:
            self._loop = asyncio.get_running_loop()
            if self._stopped.is_set():
                self._stop_signal.set()
            if self._inbox or self._preview is not None:
                self._inbox_signal.set()
        driver = asyncio.create_task(self._drive())
        failure: Exception | None = None
        try:
            while (event := await self._events.get()) is not None:
                yield event
            await driver
        except Exception as exc:
            failure = exc
            raise
        finally:
            self._close_intake()
            driver.cancel()
            self._speculation.discard()
            release = self._request_release(stop_batch=True)
            await self._cancel_compression()
            release_failure = await asyncio.to_thread(release.exception)
            if release_failure is not None and failure is not None and not self._release_reported:
                failure.add_note(
                    f"Could not release the desktop, input may still be held: {release_failure}"
                )
            await self._model.aclose()
            with self._lock:
                self._loop = None
            self._executor.shutdown(wait=False)

    def _wake(self, signal: asyncio.Event) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(signal.set)

    def _request_release(self, *, stop_batch: bool) -> Future[None]:
        with self._lock:
            if self._release is None:
                self._release = self._executor.submit(self._release_desktop, stop_batch=stop_batch)
            return self._release

    def _release_desktop(self, *, stop_batch: bool) -> None:
        with self._lock:
            opened = self._opened
        if not opened:
            return
        try:
            if stop_batch and self._ready:
                with self._desktop_lock:
                    self._desktop.stop_batch()
        finally:
            self._desktop.close()

    async def _drive(self) -> None:
        try:
            await self._converse()
        except _Stopped:
            await self._finish_stop()
        except UserTookControl as exc:
            await self._end(TaskEvent("error", str(exc)), stop_batch=False)
        except ModelError as exc:
            await self._end(TaskEvent("error", str(exc)), stop_batch=True)
        finally:
            self._events.put_nowait(None)

    async def _converse(self) -> None:
        await self._call(self._open_desktop)
        watcher = asyncio.create_task(self._watch_steps())
        try:
            await self._play()
        finally:
            watcher.cancel()

    async def _watch_steps(self) -> None:
        while True:
            steps = await asyncio.to_thread(self._desktop.board)
            if steps != self._steps:
                self._steps = steps
                self._emit(TaskEvent("steps", f"{len(steps)} steps", steps=steps))
            await asyncio.sleep(self._observe_wait_s)

    async def _play(self) -> None:
        while not self._ended:
            await self._serve_preview()
            if self._question is not None or not self._has_input:
                await self._guard(self._wait_activity())
                self._route_messages()
            else:
                await self._take_turn()

    async def _take_turn(self) -> None:
        wait_s = NO_WAIT_S if self._decision_owed() else self._observe_wait_s
        observation = await self._observe(wait_s)
        self._route_messages()
        await self._answer_confirm()
        news = (
            self._input_unanswered
            or self._owes_turn
            or self._carried
            or observation.results
            or observation.refusals
        )
        if news:
            await self._decide(observation)
        elif not observation.running:
            await self._guard(self._wait_activity())
            self._route_messages()

    async def _observe(self, wait_s: float) -> Observation:
        observation = await self._call(self._desktop.observe, wait_s)
        self._record_observation(observation)
        self._track_confirm(observation)
        return observation

    async def _serve_preview(self) -> None:
        with self._lock:
            text, self._preview = self._preview, None
        if text is None:
            return
        observation = await self._observe(NO_WAIT_S)
        screen = await self._call(self._read_screen, observation)
        known = [*self._in_flight, *self._carried]
        news = report_lines(observation)
        self._carried += news
        key = build_key(self._conversation.version, screen.key, [*known, *news])
        state = "\n".join([screen.state, *known])
        context = DraftContext(self._conversation.fork(), state, screen.jpeg, key)
        self._speculation.offer(text, context, active=self._has_input)

    def _record_observation(self, observation: Observation) -> None:
        fields = observation_fields(observation)
        if fields == self._observed:
            return
        self._observed = fields
        self._record.event(EventKind.OBSERVATION, **fields)

    async def _decide(self, observation: Observation) -> None:
        model_reply = await self._request_decision(observation)
        if model_reply is None:
            return
        text = model_reply.text
        self._add_reply(model_reply)
        try:
            reply = parse_reply(text)
            logger.info("model reply kind %s", type(reply).__name__)
        except ReplyError as exc:
            logger.warning("model reply invalid: %s; the reply was %r", exc, text)
            self._record.event(EventKind.REPLY_INVALID, error=str(exc), text=text)
            self._carried.append(f"Your last reply was invalid: {exc}")
            self._emit(TaskEvent("error", f"The model sent an invalid reply: {exc}"))
            return
        self._record.event(
            EventKind.REPLY_PARSED, reply=reply.model_dump(mode="json", by_alias=True)
        )
        try:
            await self._call(self._desktop.look, reply.look, observation)
        except StaleFrame:
            self._refuse_reply(STALE_FRAME_NOTE)
            return
        except ActionRefused as exc:
            self._refuse_reply(f"{exc} Fix the reply and send it again.")
            return
        handlers: dict[type, Callable[[Any, Observation], Awaitable[None]]] = {
            Submit: self._on_steps,
            Edit: self._on_steps,
            Continue: self._on_continue,
            StopBatch: self._on_stop_batch,
            Ask: self._on_ask,
            Say: self._on_say,
            Finish: self._on_finish,
        }
        await handlers[type(reply)](reply, observation)

    def _refuse_reply(self, note: str) -> None:
        self._record.event(EventKind.REPLY_REFUSED, note=note)
        self._carried.append(note)

    def _add_reply(self, model_reply: ModelReply) -> None:
        with self._lock:
            if self._stopped.is_set():
                raise _Stopped
            self._conversation.add_reply(model_reply)
        self._start_compression()

    async def _cancel_compression(self) -> None:
        if self._compression is not None:
            self._compression.cancel()
            await asyncio.gather(self._compression, return_exceptions=True)

    def _start_compression(self) -> None:
        prefix = self._conversation.pending_summary
        if prefix and self._compression is None:
            self._compression = asyncio.create_task(self._compress(prefix))

    async def _compress(self, prefix: tuple[Turn, ...]) -> None:
        try:
            history = [{"role": turn.role, "content": turn.text} for turn in prefix]
            summary = await self._model.summarize(history)
            with self._lock:
                if self._stopped.is_set() or self._intake_closed:
                    return
                self._conversation.compress(prefix, summary)
            self._speculation.discard()
        except ModelError as error:
            self._emit(TaskEvent("error", f"History compression failed: {error}"))
        finally:
            self._compression = None

    async def _request_decision(self, observation: Observation) -> ModelReply | None:
        generation = self._routed_generation
        screen = await self._call(self._read_screen, observation)
        carried, self._carried = self._carried, []
        self._in_flight = [*carried, *report_lines(observation)]
        claim = self._take_claim(screen)
        self._checking = observation.running and not self._input_unanswered and not self._owes_turn
        flags = (self._input_unanswered, self._owes_turn)
        self._input_unanswered = False
        self._turn_was_owed = self._owes_turn
        self._owes_turn = False
        messages = self._conversation.messages("\n".join([screen.state, *carried]), screen.jpeg)
        logger.info("model request with %d messages", len(messages))
        self._emit(TaskEvent("thinking", "Thinking"))
        idle = not observation.running and observation.held is None
        self._stream = _Stream(observation, {}) if idle else None
        on_text = None if self._stream is None else self._take_streamed
        text = await self._await_reply(self._request_reply(messages, claim, on_text), generation)
        in_flight, self._in_flight = self._in_flight, []
        if text is None:
            logger.info("model request superseded")
            self._record.event(EventKind.REQUEST_DROPPED)
            self._input_unanswered, self._owes_turn = flags
            if self._checking:
                self._owes_turn = True
            self._carried = [*in_flight, *self._carried]
        return text

    def _take_claim(self, screen: _Screen) -> tuple[str, str] | None:
        claim = self._additions.take_claim(self._conversation.version)
        if claim is None:
            return None
        return claim.text, build_key(claim.version, screen.key, self._in_flight)

    async def _request_reply(
        self, messages: list[dict], claim: tuple[str, str] | None, on_text: TextHandler | None
    ) -> ModelReply:
        if claim is not None:
            drafted = await self._speculation.claim(*claim)
            if drafted is not None:
                logger.info("model reply taken from the draft")
                self._record.event(EventKind.DRAFT_CLAIMED, claim=claim[0], text=drafted.text)
                return drafted
        return await self._model.complete(messages, Purpose.TURN, on_text)

    async def _take_streamed(self, text: str) -> None:
        stream = self._stream
        if stream is None or stream.failure is not None:
            return
        fresh = self._fresh_actions(stream, text)
        if not fresh:
            return
        first = not stream.taken
        try:
            await self._call(self._send_streamed, fresh, stream.observation, first)
        except StaleFrame:
            stream.failure = STALE_FRAME_NOTE
            return
        except ActionRefused as exc:
            stream.failure = f"{exc} Fix the reply and send it again."
            return
        for action in fresh:
            stream.taken[action.id] = action
        self._record.event(EventKind.ACTIONS_STREAMED, ids=[action.id for action in fresh])
        self._sent_ids.update(action.id for action in fresh)
        logger.info("streamed %s", ", ".join(action.id for action in fresh))

    def _fresh_actions(self, stream: _Stream, text: str) -> list[DesktopAction]:
        fresh: list[DesktopAction] = []
        for action in closed_actions(text):
            if action.id in stream.taken:
                continue
            if action.id in self._sent_ids:
                break
            fresh.append(action)
        return fresh

    def _send_streamed(
        self, actions: list[DesktopAction], observation: Observation, first: bool  # noqa: FBT001
    ) -> None:
        with self._desktop_lock:
            if self._stopped.is_set():
                raise _Stopped
            if first:
                self._desktop.submit_actions(actions, observation)
            else:
                self._desktop.append_actions(actions, observation)

    async def _await_reply(self, work: Awaitable[ModelReply], generation: int) -> ModelReply | None:
        request = asyncio.ensure_future(work)
        request.add_done_callback(keep_outcome)
        try:
            while True:
                await self._wait_for_news(request)
                if self._stopped.is_set():
                    raise _Stopped
                if generation != self._generation and not self._streamed():
                    return None
                if self._checking and self._desktop.batch_finished():
                    return None
                if request.done():
                    return request.result()
                await self._serve_preview()
        finally:
            request.cancel()

    async def _wait_for_news(self, request: asyncio.Future[ModelReply]) -> None:
        activity = asyncio.ensure_future(self._wait_activity())
        stop = asyncio.ensure_future(self._stop_signal.wait())
        try:
            await asyncio.wait(
                {request, activity, stop},
                timeout=self._observe_wait_s if self._checking else None,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            activity.cancel()
            stop.cancel()

    async def _on_continue(self, reply: Continue, observation: Observation) -> None:
        self._leave_batch_alone(observation)

    async def _on_stop_batch(self, reply: StopBatch, observation: Observation) -> None:
        await self._call(self._desktop.stop_batch)
        self._withdraw_confirm()
        self._owes_turn = True

    async def _on_say(self, reply: Say, observation: Observation) -> None:
        self._emit(TaskEvent("say", reply.text))
        self._leave_batch_alone(observation)

    def _leave_batch_alone(self, observation: Observation) -> None:
        if observation.running:
            return
        if self._turn_was_owed:
            self._emit(TaskEvent("progress", "The agent is waiting for you."))
            return
        self._owes_turn = True
        if observation.held is not None:
            self._carried.append(
                f"The batch is held at {observation.held}. Rewrite it or remove it."
            )
        else:
            self._carried.append("No batch is running.")

    async def _on_finish(self, reply: Finish, observation: Observation) -> None:
        if not self._close_intake_unless_unread():
            self._carried.append(FINISH_OVERTAKEN_NOTE)
            return
        await self._end(TaskEvent("finish", reply.text), stop_batch=True)

    def _close_intake_unless_unread(self) -> bool:
        with self._lock:
            if self._inbox:
                return False
            self._intake_closed = True
            return True

    def _close_intake(self) -> None:
        with self._lock:
            self._intake_closed = True

    async def _on_ask(self, reply: Ask, observation: Observation) -> None:
        await self._call(self._desktop.stop_batch)
        self._withdraw_confirm()
        self._question = uuid.uuid4().hex
        self._emit(TaskEvent("question", reply.text, self._question, tuple(reply.choices)))

    def _streamed(self) -> bool:
        return self._stream is not None and bool(self._stream.taken)

    async def _on_steps(self, reply: Submit | Edit, observation: Observation) -> None:
        stream, self._stream = self._stream, None
        if isinstance(reply, Submit) and stream is not None and stream.taken:
            await self._finish_stream(reply, stream)
            return
        problem = self._step_problem(reply, observation)
        if problem is not None:
            self._refuse_reply(problem)
            return
        try:
            await self._call(self._apply_unless_stopped, reply, observation)
        except StaleFrame:
            self._refuse_reply(STALE_FRAME_NOTE)
            return
        except ActionRefused as exc:
            self._refuse_reply(f"{exc} Fix the reply and send it again.")
            return
        self._record.event(EventKind.ACTIONS_APPLIED, ids=self._step_ids(reply))
        self._sent_ids.update(self._step_ids(reply))
        self._emit(TaskEvent("acting", f"Sent {len(self._step_ids(reply))} steps."))

    async def _finish_stream(self, reply: Submit, stream: _Stream) -> None:
        changed = [a.id for a in reply.actions if a.id in stream.taken and stream.taken[a.id] != a]
        if changed:
            self._refuse_reply(
                f"These actions were sent while your reply streamed and your final reply changed them: "
                f"{', '.join(changed)}. The streamed version plays. Use edit to change them."
            )
        if stream.failure is not None:
            self._refuse_reply(stream.failure)
            return
        rest = [a for a in reply.actions if a.id not in stream.taken]
        used = [a.id for a in rest if a.id in self._sent_ids]
        if used:
            self._refuse_reply(
                f"Nothing more was sent: these ids were used before: {', '.join(used)}. Use new ids."
            )
            return
        if rest:
            await self._take_streamed_rest(rest, stream)
        self._emit(TaskEvent("acting", f"Sent {len(reply.actions)} steps."))

    async def _take_streamed_rest(self, rest: list[DesktopAction], stream: _Stream) -> None:
        try:
            await self._call(self._send_streamed, rest, stream.observation, False)
        except StaleFrame:
            self._refuse_reply(STALE_FRAME_NOTE)
            return
        except ActionRefused as exc:
            self._refuse_reply(f"{exc} Fix the reply and send it again.")
            return
        self._record.event(EventKind.ACTIONS_APPLIED, ids=[action.id for action in rest])
        self._sent_ids.update(action.id for action in rest)

    def _step_problem(self, reply: Submit | Edit, observation: Observation) -> str | None:
        used = [i for i in self._step_ids(reply) if i in self._sent_ids]
        if isinstance(reply, Submit):
            return self._submit_problem(used, observation)
        return self._edit_problem(used, observation)

    @staticmethod
    def _submit_problem(used: list[str], observation: Observation) -> str | None:
        if observation.held is not None:
            return (
                f"Nothing was sent: a batch is held at {observation.held}. "
                "Use edit to rewrite or remove it, or stop_batch."
            )
        if observation.running:
            return "Nothing was sent: a batch is running. Use edit to add steps."
        if used:
            return f"Nothing was sent: these ids were used before: {', '.join(used)}. Use new ids."
        return None

    @staticmethod
    def _edit_problem(used: list[str], observation: Observation) -> str | None:
        editable = {*observation.pending, observation.held}
        started = [i for i in used if i not in editable]
        if started:
            return (
                f"Nothing was sent: these steps already started or ended: {', '.join(started)}. "
                "Send them again with new ids."
            )
        return None

    @staticmethod
    def _step_ids(reply: Submit | Edit) -> list[str]:
        actions = reply.actions if isinstance(reply, Submit) else reply.set_
        return action_ids(actions)

    @staticmethod
    def _read_screen(observation: Observation) -> _Screen:
        return _Screen(observation.state, observation.jpeg, observation.key)

    def _apply_unless_stopped(self, reply: Submit | Edit, observation: Observation) -> None:
        with self._desktop_lock:
            if self._stopped.is_set():
                raise _Stopped
            if self._checking and isinstance(reply, Edit):
                self._desktop.apply_check(reply, observation)
            else:
                self._desktop.apply(reply, observation)

    def _open_desktop(self) -> None:
        with self._lock:
            if self._stopped.is_set():
                raise _Stopped
            self._opened = True
        logger.info("desktop open")
        self._record.event(EventKind.DESKTOP_OPEN)
        self._desktop.open()
        self._ready = True
        logger.info("desktop ready")
        self._record.event(EventKind.DESKTOP_READY)

    def _route_messages(self) -> None:
        with self._lock:
            messages, self._inbox = self._inbox, []
            picked, self._picked = self._picked, []
            self._routed_generation = self._generation
        for question_id, verdict in picked:
            confirm = self._confirm
            if confirm is not None and confirm.question_id == question_id:
                self._verdicts.append((verdict, confirm))
                self._record.event(
                    EventKind.MESSAGE_ROUTED, question_id=question_id, route=Route.VERDICT
                )
        accepted = []
        for message in messages:
            confirm = self._confirm
            if confirm is not None and message.question_id == confirm.question_id:
                self._route_confirm_answer(message, confirm)
                continue
            accepted.append(message)
        self._accept(accepted)

    def _route_confirm_answer(self, message: _Message, confirm: _Confirm) -> None:
        self._verdict_answers.append((message, confirm))
        self._record_route(message, Route.SPOKEN_VERDICT)

    def _accept(self, messages: list[_Message]) -> None:
        for message in messages:
            self._add_message(message)
        if messages and not self._has_input:
            self._start_compression()
        self._has_input = self._has_input or bool(messages)
        self._input_unanswered = self._input_unanswered or bool(messages)

    def _record_route(self, message: _Message, route: Route) -> None:
        self._record.event(
            EventKind.MESSAGE_ROUTED,
            instruction_id=message.instruction.instruction_id,
            question_id=message.question_id,
            route=route,
        )

    def _add_message(self, message: _Message) -> None:
        instruction = message.instruction
        if self._question is not None and instruction.corrects is None:
            self._record_route(message, Route.ANSWER)
            self._answer_question(instruction, self._question)
            return
        self._record_route(
            message, Route.INSTRUCTION if instruction.corrects is None else Route.CORRECTION
        )
        before = self._conversation.version
        self._conversation.add_instruction(instruction)
        self._additions.add_instruction(instruction, before, self._conversation.version)

    def _answer_question(self, instruction: Instruction, question_id: str) -> None:
        self._conversation.add_answer(instruction, question_id)
        self._additions.add_foreign()
        self._emit(TaskEvent("answer_accepted", instruction.text, question_id))
        self._question = None

    def _track_confirm(self, observation: Observation) -> None:
        request = observation.confirming
        current = self._confirm
        if request is None:
            self._withdraw_confirm()
            return
        if current is not None and current.request.action is request.action:
            return
        self._withdraw_confirm()
        self._confirm = _Confirm(uuid.uuid4().hex, request)
        self._emit(
            TaskEvent(
                "question",
                request.question,
                self._confirm.question_id,
                CONFIRM_CHOICES,
                confirm=True,
            )
        )

    def _withdraw_confirm(self) -> None:
        confirm, self._confirm = self._confirm, None
        if confirm is not None:
            self._emit(TaskEvent("answer_accepted", "The request ended.", confirm.question_id))

    async def _read_verdict_answers(self) -> None:
        answers, self._verdict_answers = self._verdict_answers, []
        for message, confirm in answers:
            if self._confirm is not confirm:
                self._accept([message])
                continue
            answer = message.instruction.text
            reading = await self._guard(self._model.read_verdict(confirm.request.question, answer))
            self._record.event(
                EventKind.VERDICT_READ, answer=answer, verdict=reading.verdict, rest=reading.rest
            )
            if reading.verdict is Verdict.UNCLEAR:
                self._emit(TaskEvent("progress", "Say yes or no to answer the question."))
                self._accept([message])
                continue
            self._verdicts.append((reading.verdict, confirm))
            if reading.rest:
                rest_id = f"{message.instruction.instruction_id}{REST_SUFFIX}"
                self._accept([_Message(Instruction(rest_id, reading.rest, None), None)])

    async def _answer_confirm(self) -> None:
        await self._read_verdict_answers()
        verdicts, self._verdicts = self._verdicts, []
        for verdict, confirm in verdicts:
            if self._confirm is not confirm:
                continue
            self._confirm = None
            request = confirm.request
            self._record.event(
                EventKind.CONFIRM_VERDICT, verdict=verdict, question=request.question
            )
            try:
                if verdict is Verdict.APPROVE:
                    await self._call(self._approve, request)
                else:
                    await self._call(self._reject, request)
            except ApprovalStale as exc:
                self._carried.append(
                    f"The user answered {verdict} to {request.question!r} but it no longer "
                    f"applied: {exc}. Nothing ran for it."
                )
                self._emit(TaskEvent("error", f"The answer no longer applies: {exc}"))
                continue
            self._emit(TaskEvent("answer_accepted", verdict, confirm.question_id))
            if verdict is Verdict.REJECT:
                self._carried.append(
                    f"The user rejected {request.question!r}. The rest of the batch was dropped."
                )
                self._owes_turn = True

    def _approve(self, request: ConfirmRequest) -> None:
        self._desktop.approve(request, self._prepare_approved)

    def _prepare_approved(self) -> None:
        if self._stopped.is_set():
            raise _Stopped
        if self._restore_focus is not None:
            self._restore_focus()
        if self._stopped.is_set():
            raise _Stopped

    def _reject(self, request: ConfirmRequest) -> None:
        with self._desktop_lock:
            if self._stopped.is_set():
                raise _Stopped
            self._desktop.reject(request)

    async def _wait_activity(self) -> None:
        while True:
            self._inbox_signal.clear()
            if self._input_pending():
                return
            await self._inbox_signal.wait()

    def _decision_owed(self) -> bool:
        return self._input_pending() or self._input_unanswered or self._owes_turn

    def _input_pending(self) -> bool:
        with self._lock:
            return bool(self._inbox) or bool(self._picked) or self._preview is not None

    async def _call(self, function, *args):
        return await self._guard(asyncio.to_thread(function, *args))

    async def _guard(self, awaitable):
        if self._stopped.is_set():
            awaitable.close()
            raise _Stopped
        work = asyncio.ensure_future(awaitable)
        stop_wait = asyncio.ensure_future(self._stop_signal.wait())
        try:
            await asyncio.wait({work, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
            if self._stopped.is_set():
                raise _Stopped
            return work.result()
        finally:
            stop_wait.cancel()
            work.cancel()

    def _emit(self, event: TaskEvent) -> None:
        if not self._stopped.is_set():
            self._put(event)

    def _put(self, event: TaskEvent) -> None:
        self._record.event(EventKind.TASK_EVENT, event=event)
        self._events.put_nowait(event)

    async def _end(self, final: TaskEvent, *, stop_batch: bool) -> None:
        if self._stopped.is_set():
            raise _Stopped
        self._close_intake()
        await self._report_release_failure(stop_batch=stop_batch)
        self._put(final)
        self._ended = True

    async def _finish_stop(self) -> None:
        await self._report_release_failure(stop_batch=True)
        self._put(TaskEvent("stop", "Stopped"))
        self._ended = True

    async def _report_release_failure(self, *, stop_batch: bool) -> None:
        self._release_reported = True
        release = self._request_release(stop_batch=stop_batch)
        failure = await asyncio.to_thread(release.exception)
        if failure is not None:
            self._put(TaskEvent("error", f"Could not release the desktop: {failure}"))
