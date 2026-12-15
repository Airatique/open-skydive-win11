import re
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from difflib import SequenceMatcher
from importlib import import_module
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import QObject, Signal

from open_skydive.voice.microphone import SAMPLE_BYTES, SAMPLE_RATE

if TYPE_CHECKING:
    from parakeet_mlx.alignment import AlignedToken

INT16_FULL_SCALE = 32768.0
WORD_START = " "
OVERLAP_TOLERANCE_S = 0.1
DUPLICATE_WINDOW_S = 1.0
MAX_DUPLICATE_WORDS = 5
BUFFER_TRIM_S = 15.0
SENTENCE_END_MARKS = (".", "?", "!")
NON_WORD_CHARACTERS = re.compile(r"\W")


@dataclass(frozen=True)
class Word:
    text: str
    start_s: float
    end_s: float


@dataclass(frozen=True)
class SpeechUpdate:
    utterance_id: int
    revision: int
    stable: tuple[Word, ...]
    uncertain: tuple[Word, ...]
    final: bool
    heard_s: float

    @property
    def stable_text(self) -> str:
        return " ".join(word.text for word in self.stable)

    @property
    def text(self) -> str:
        return " ".join(word.text for word in (*self.stable, *self.uncertain))


@dataclass(frozen=True)
class TranscriptionFailure:
    utterance_id: int
    final: bool
    text: str


class TranscriptionError(Exception):
    pass


@dataclass(frozen=True)
class Job:
    generation: int
    utterance_id: int
    pcm: bytes
    final: bool


GIGAAM_MODEL = "gigaam:v4_rnnt"
GIGAAM_CONTEXT_MS = 640


class GigaAMUtterance:
    """Feed only the unseen suffix of each cumulative microphone snapshot."""

    def __init__(self, utterance_id: int, stream: Any, to_tensor: Callable) -> None:
        self._id = utterance_id
        self._stream = stream
        self._to_tensor = to_tensor
        self._offset = 0
        self._revision = 0
        self._words: list[Word] = []

    def advance(self, pcm: bytes, *, final: bool) -> SpeechUpdate:
        if len(pcm) < self._offset:
            raise TranscriptionError("GigaAM received a shorter microphone snapshot")
        try:
            if len(pcm) > self._offset:
                samples = _decode_samples(memoryview(pcm)[self._offset :])
                self._append(self._stream.transcribe_partial(self._to_tensor(samples)))
                self._offset = len(pcm)
            if final and self._offset:
                self._append(self._stream.flush())
        except Exception as error:
            raise TranscriptionError(f"GigaAM streaming failed: {error}") from error
        self._revision += 1
        return SpeechUpdate(
            self._id,
            self._revision,
            tuple(self._words),
            (),
            final,
            self._offset / (SAMPLE_BYTES * SAMPLE_RATE),
        )

    def _append(self, result: Any) -> None:
        # The SDK publishes completed words with absolute times in this utterance.
        self._words.extend(Word(w.text, w.start, w.end) for w in result["e2e"].words)


def _load_gigaam() -> Callable[[int], GigaAMUtterance]:
    try:
        sdk = import_module("gigaam")
        torch = import_module("torch")
    except ModuleNotFoundError as error:
        raise TranscriptionError("Run uv run --extra gigaam open-skydive") from error
    model = sdk.load_model("v4_rnnt", device="cpu", fp16_encoder=False)

    def start(utterance_id: int) -> GigaAMUtterance:
        try:
            stream = sdk.GigaAMStreaming(
                model, future_context_ms=GIGAAM_CONTEXT_MS, word_timestamps=True
            )
        except Exception as error:
            raise TranscriptionError(f"Cannot start GigaAM stream: {error}") from error
        return GigaAMUtterance(utterance_id, stream, torch.from_numpy)

    return start


class ParakeetDecoder:
    def __init__(self, model_id: str) -> None:
        self._model = import_module("parakeet_mlx").from_pretrained(model_id)
        self._array = import_module("mlx.core").array
        self._get_logmel = import_module("parakeet_mlx.audio").get_logmel

    def __call__(self, samples: np.ndarray) -> list[Word]:
        try:
            mel = self._get_logmel(self._array(samples), self._model.preprocessor_config)
            result = self._model.generate(mel)[0]
        except Exception as error:
            raise TranscriptionError(f"Parakeet inference failed: {error}") from error
        return words_of([token for sentence in result.sentences for token in sentence.tokens])


def words_of(tokens: list["AlignedToken"]) -> list[Word]:
    words: list[Word] = []
    for token in tokens:
        if words and not token.text.startswith(WORD_START):
            last = words[-1]
            words[-1] = Word(last.text + token.text, last.start_s, token.end)
        else:
            words.append(Word(token.text.strip(), token.start, token.end))
    return [word for word in words if word.text.strip()]


class Utterance:
    def __init__(self, utterance_id: int, decode: Callable[[np.ndarray], list[Word]]) -> None:
        self._utterance_id = utterance_id
        self._decode = decode
        self._committed: list[Word] = []
        self._hypothesis: list[Word] = []
        self._trim_s = 0.0
        self._trim_index = 0
        self._revision = 0

    def advance(self, pcm: bytes, *, final: bool) -> SpeechUpdate:
        samples = _decode_samples(pcm)
        return self.finish(samples) if final else self.listen(samples)

    def listen(self, samples: np.ndarray) -> SpeechUpdate:
        fresh = self._decode_new_words(samples)
        agreed = _common_prefix(self._hypothesis, fresh[:-1])
        self._committed.extend(agreed)
        self._hypothesis = fresh[len(agreed) :]
        self._trim_buffer(len(samples) / SAMPLE_RATE)
        return self._announce(samples, final=False)

    def finish(self, samples: np.ndarray) -> SpeechUpdate:
        self._committed.extend(self._decode_new_words(samples))
        self._hypothesis = []
        return self._announce(samples, final=True)

    def _decode_new_words(self, samples: np.ndarray) -> list[Word]:
        tail = samples[round(self._trim_s * SAMPLE_RATE) :]
        if tail.size == 0:
            return []
        shifted = [
            Word(word.text, word.start_s + self._trim_s, word.end_s + self._trim_s)
            for word in self._decode(tail)
        ]
        inside = self._committed[self._trim_index :]
        if inside:
            return _follow_committed(inside, shifted)
        return shifted[self._repeated_word_count(shifted) :]

    def _repeated_word_count(self, fresh: list[Word]) -> int:
        if (
            not self._committed
            or not fresh
            or fresh[0].start_s - self._committed[-1].end_s >= DUPLICATE_WINDOW_S
        ):
            return 0
        longest = min(MAX_DUPLICATE_WORDS, len(self._committed), len(fresh))
        for count in range(longest, 0, -1):
            if _agree(self._committed[-count:], fresh[:count]):
                return count
        return 0

    def _trim_buffer(self, total_s: float) -> None:
        if total_s - self._trim_s <= BUFFER_TRIM_S or not self._committed:
            return
        sentence_ends = [
            index
            for index, word in enumerate(self._committed)
            if word.text.endswith(SENTENCE_END_MARKS)
        ]
        anchor = sentence_ends[-1] if sentence_ends else len(self._committed) - 1
        if self._committed[anchor].end_s > self._trim_s:
            self._trim_s = self._committed[anchor].end_s
            self._trim_index = anchor + 1

    def _announce(self, samples: np.ndarray, *, final: bool) -> SpeechUpdate:
        self._revision += 1
        return SpeechUpdate(
            self._utterance_id,
            self._revision,
            tuple(self._committed),
            tuple(self._hypothesis),
            final,
            len(samples) / SAMPLE_RATE,
        )


type StartUtterance = Callable[[int], Utterance | GigaAMUtterance]


def _load_backend(model_id: str) -> StartUtterance:
    if model_id == GIGAAM_MODEL:
        return _load_gigaam()
    if model_id.startswith("gigaam:"):
        raise TranscriptionError(f"Unsupported GigaAM model. Use {GIGAAM_MODEL}")
    decode = ParakeetDecoder(model_id)
    return lambda utterance_id: Utterance(utterance_id, decode)


class Transcriber(QObject):
    updated = Signal(object)
    failed = Signal(object)

    def __init__(self, model_id: str) -> None:
        super().__init__()
        self._model_id = model_id
        self._loaded: Future[None] = Future()
        self._condition = threading.Condition()
        self._finals: deque[tuple[int, bytes]] = deque()
        self._snapshots: dict[int, bytes] = {}
        self._finished: set[int] = set()
        self._generation = 0
        self._closed = False
        self._utterances: dict[int, Utterance | GigaAMUtterance] = {}
        self._utterances_generation = 0
        self._worker = threading.Thread(target=self._work, name="transcriber", daemon=True)
        self._worker.start()
        self._loaded.result()

    def listen(self, utterance_id: int, pcm: bytes) -> None:
        _require_whole_samples(pcm)
        with self._condition:
            if utterance_id in self._finished:
                return
            self._snapshots[utterance_id] = pcm
            self._condition.notify()

    def finish(self, utterance_id: int, pcm: bytes) -> None:
        _require_whole_samples(pcm)
        with self._condition:
            self._finished.add(utterance_id)
            self._snapshots.pop(utterance_id, None)
            self._finals.append((utterance_id, pcm))
            self._condition.notify()

    def discard(self) -> None:
        with self._condition:
            self._finals.clear()
            self._snapshots.clear()
            self._finished.clear()
            self._generation += 1

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify()
        self._worker.join()

    def _work(self) -> None:
        try:
            start = _load_backend(self._model_id)
        except Exception as error:  # noqa: BLE001
            self._loaded.set_exception(error)
            return
        self._loaded.set_result(None)
        while (job := self._next_job()) is not None:
            self._run(job, start)

    def _next_job(self) -> Job | None:
        with self._condition:
            self._condition.wait_for(lambda: self._closed or self._finals or self._snapshots)
            if self._closed:
                return None
            if self._utterances_generation != self._generation:
                self._utterances.clear()
                self._utterances_generation = self._generation
            if self._finals:
                utterance_id, pcm = self._finals.popleft()
                return Job(self._generation, utterance_id, pcm, final=True)
            utterance_id = next(iter(self._snapshots))
            return Job(
                self._generation, utterance_id, self._snapshots.pop(utterance_id), final=False
            )

    def _run(self, job: Job, start: StartUtterance) -> None:
        try:
            update = self._advance(job, start)
        except TranscriptionError as error:
            self._utterances.pop(job.utterance_id, None)
            if self._is_current(job):
                self.failed.emit(TranscriptionFailure(job.utterance_id, job.final, str(error)))
            return
        if self._is_current(job):
            self.updated.emit(update)

    def _advance(self, job: Job, start: StartUtterance) -> SpeechUpdate:
        utterance = self._utterances.get(job.utterance_id)
        if utterance is None:
            utterance = start(job.utterance_id)
            self._utterances[job.utterance_id] = utterance
        if job.final:
            del self._utterances[job.utterance_id]
        return utterance.advance(job.pcm, final=job.final)

    def _is_current(self, job: Job) -> bool:
        with self._condition:
            return not self._closed and job.generation == self._generation


def _agree(left: list[Word], right: list[Word]) -> bool:
    return [_comparable(word) for word in left] == [_comparable(word) for word in right]


def _comparable(word: Word) -> str:
    return NON_WORD_CHARACTERS.sub("", word.text).lower()


def _follow_committed(committed: list[Word], fresh: list[Word]) -> list[Word]:
    matcher = SequenceMatcher(
        None,
        [_comparable(word) for word in committed],
        [_comparable(word) for word in fresh],
        autojunk=False,
    )
    blocks = [block for block in matcher.get_matching_blocks() if block.size]
    if not blocks:
        boundary_s = committed[-1].end_s - OVERLAP_TOLERANCE_S
        return [word for word in fresh if word.start_s >= boundary_s]
    last = blocks[-1]
    unmatched_committed = len(committed) - (last.a + last.size)
    return fresh[last.b + last.size + unmatched_committed :]


def _common_prefix(previous: list[Word], fresh: list[Word]) -> list[Word]:
    length = 0
    for old, new in zip(previous, fresh, strict=False):
        if _comparable(old) != _comparable(new):
            break
        length += 1
    return fresh[:length]


def _require_whole_samples(pcm: bytes) -> None:
    if len(pcm) % 2:
        raise TranscriptionError(f"The utterance holds an odd number of bytes: {len(pcm)}")


def _decode_samples(pcm: bytes | memoryview) -> np.ndarray:
    int16 = np.frombuffer(pcm, dtype="<i2")
    return int16.astype(np.float32) / INT16_FULL_SCALE
