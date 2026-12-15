import itertools
import math
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum

import numpy as np
import webrtcvad
from PySide6.QtCore import QCoreApplication, QIODevice, QMicrophonePermission, QObject, Qt, Signal
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSource, QMediaDevices

from open_skydive.settings import Timings

SAMPLE_RATE = 16000
SAMPLE_BYTES = 2
FRAME_MS = 30
VAD_AGGRESSIVENESS = 3
PREROLL_MS = 90
MIN_SPEECH_MS = 150

FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * SAMPLE_BYTES
PREROLL_FRAMES = PREROLL_MS // FRAME_MS
MIN_SPEECH_FRAMES = MIN_SPEECH_MS // FRAME_MS

SAMPLE_FORMATS = {
    QAudioFormat.SampleFormat.UInt8: np.dtype("u1"),
    QAudioFormat.SampleFormat.Int16: np.dtype("<i2"),
    QAudioFormat.SampleFormat.Int32: np.dtype("<i4"),
    QAudioFormat.SampleFormat.Float: np.dtype("<f4"),
}

MICROPHONE_DENIED = (
    "Microphone access is off. Allow Microphone for this app in "
    "System Settings, Privacy and Security, then start listening again."
)
MICROPHONE_PERMISSION = "Microphone"
MICROPHONE_MISSING = "No microphone was found. Connect one and start listening again."
MICROPHONE_LOST = "The microphone stopped. Check that it is connected, then start listening again."
MICROPHONE_UNREADABLE = "The microphone uses an audio format this app cannot read: {reason}"


class PcmConverter:
    def __init__(self, audio_format: QAudioFormat):
        sample_format = audio_format.sampleFormat()
        if sample_format not in SAMPLE_FORMATS:
            raise ValueError(f"unsupported sample format {sample_format}")
        if audio_format.channelCount() < 1 or audio_format.sampleRate() < 1:
            raise ValueError("the audio format has no channels or no sample rate")
        self._dtype = SAMPLE_FORMATS[sample_format]
        self._channels = audio_format.channelCount()
        self._rate = audio_format.sampleRate()
        self._frame_bytes = self._dtype.itemsize * self._channels
        self._partial = bytearray()
        self._tail = np.empty(0, dtype=np.int64)
        self._tail_start = 0
        self._out_count = 0

    def feed(self, data: bytes | bytearray | memoryview) -> bytes:
        self._partial += data
        whole = len(self._partial) // self._frame_bytes * self._frame_bytes
        raw = bytes(self._partial[:whole])
        del self._partial[:whole]
        mono = self._mix_to_mono(raw)
        return self._resample(mono).astype("<i2").tobytes()

    def _mix_to_mono(self, raw: bytes) -> np.ndarray:
        values = np.frombuffer(raw, dtype=self._dtype).reshape(-1, self._channels)
        if self._dtype.kind == "u":
            scaled = (values.astype(np.int64) - 128) * 256
        elif self._dtype.kind == "f":
            scaled = np.rint(np.clip(values, -1.0, 1.0) * 32767).astype(np.int64)
        else:
            scaled = values.astype(np.int64) * 32768 // (1 << (8 * self._dtype.itemsize - 1))
        return scaled.sum(axis=1) // self._channels

    def _resample(self, mono: np.ndarray) -> np.ndarray:
        buffer = np.concatenate([self._tail, mono])
        available = self._tail_start + len(buffer)
        candidates = np.arange(
            self._out_count, available * SAMPLE_RATE // self._rate + 2, dtype=np.int64
        )
        position = candidates * self._rate
        index = position // SAMPLE_RATE
        fraction = position % SAMPLE_RATE
        ready = index + (fraction > 0) < available
        index, fraction = index[ready], fraction[ready]
        local = index - self._tail_start
        before = buffer[local]
        after = buffer[np.minimum(local + 1, len(buffer) - 1)]
        output = (before * (SAMPLE_RATE - fraction) + after * fraction) // SAMPLE_RATE
        self._out_count += len(index)
        keep_from = min(self._out_count * self._rate // SAMPLE_RATE, available)
        self._tail = buffer[keep_from - self._tail_start :]
        self._tail_start = keep_from
        return output


def count_frames(milliseconds: int) -> int:
    return math.ceil(milliseconds / FRAME_MS)


class SegmentKind(Enum):
    STARTED = "started"
    SNAPSHOT = "snapshot"
    SILENCE = "silence"
    FINISHED = "finished"


@dataclass(frozen=True)
class SegmentEvent:
    kind: SegmentKind
    utterance_id: int
    pcm: bytes = b""
    silence_ms: int = 0
    speech_end_ms: int = 0


class UtteranceSegmenter:
    def __init__(self, timings: Timings, utterance_ids: Iterator[int] | None = None):
        self._vad = webrtcvad.Vad(VAD_AGGRESSIVENESS)
        self._snapshot_frames = count_frames(timings.snapshot_interval_ms)
        self._pause_snapshot_frames = count_frames(timings.pause_snapshot_ms)
        self._end_pause_frames = count_frames(timings.end_pause_ms)
        self._ids = itertools.count(1) if utterance_ids is None else utterance_ids
        self._partial = bytearray()
        self._preroll: deque[bytes] = deque(maxlen=PREROLL_FRAMES)
        self._utterance_id = 0
        self._reset()

    def feed_events(self, pcm: bytes) -> list[SegmentEvent]:
        self._partial += pcm
        events = []
        while len(self._partial) >= FRAME_BYTES:
            frame = bytes(self._partial[:FRAME_BYTES])
            del self._partial[:FRAME_BYTES]
            events.extend(self._take_frame(frame))
        return events

    def _reset(self) -> None:
        self._frames: list[bytes] = []
        self._speech_frames = 0
        self._silent_run = 0
        self._frames_since_snapshot = 0
        self._speech_since_snapshot = False

    def _take_frame(self, frame: bytes) -> list[SegmentEvent]:
        speech = self._vad.is_speech(frame, SAMPLE_RATE)
        if not self._frames:
            if speech:
                self._begin(frame)
            else:
                self._preroll.append(frame)
            return []
        self._frames.append(frame)
        self._frames_since_snapshot += 1
        if speech:
            return self._take_speech()
        return self._take_silence()

    def _begin(self, frame: bytes) -> None:
        self._frames = [*self._preroll, frame]
        self._preroll.clear()
        self._utterance_id = next(self._ids)
        self._speech_frames = 1
        self._silent_run = 0
        self._frames_since_snapshot = 1
        self._speech_since_snapshot = True

    def _take_speech(self) -> list[SegmentEvent]:
        events = []
        was_started = self._is_started()
        if was_started and self._silent_run > 0:
            events.append(self._silence_event(0))
        self._speech_frames += 1
        self._silent_run = 0
        self._speech_since_snapshot = True
        if not was_started and self._is_started():
            events.append(self._event(SegmentKind.STARTED))
        if self._is_started() and self._frames_since_snapshot >= self._snapshot_frames:
            events.append(self._snapshot())
        return events

    def _take_silence(self) -> list[SegmentEvent]:
        self._silent_run += 1
        events = []
        if self._is_started():
            events.append(self._silence_event(self._silent_run * FRAME_MS))
            if self._silent_run == self._pause_snapshot_frames and self._speech_since_snapshot:
                events.append(self._snapshot())
        if self._silent_run >= self._end_pause_frames:
            events.extend(self._finish())
        return events

    def _finish(self) -> list[SegmentEvent]:
        events = []
        if self._is_started():
            events.append(self._event(SegmentKind.FINISHED, pcm=b"".join(self._frames)))
        self._reset()
        return events

    def _snapshot(self) -> SegmentEvent:
        self._frames_since_snapshot = 0
        self._speech_since_snapshot = False
        return self._event(SegmentKind.SNAPSHOT, pcm=b"".join(self._frames))

    def _silence_event(self, silence_ms: int) -> SegmentEvent:
        speech_end_ms = len(self._frames) * FRAME_MS - silence_ms
        return SegmentEvent(SegmentKind.SILENCE, self._utterance_id, b"", silence_ms, speech_end_ms)

    def _is_started(self) -> bool:
        return self._speech_frames >= MIN_SPEECH_FRAMES

    def _event(self, kind: SegmentKind, pcm: bytes = b"") -> SegmentEvent:
        return SegmentEvent(kind, self._utterance_id, pcm)


@dataclass
class _Capture:
    source: QAudioSource
    input: QIODevice
    converter: PcmConverter
    segmenter: UtteranceSegmenter


class Microphone(QObject):
    speech_started = Signal(int)
    snapshot = Signal(int, bytes)
    silence = Signal(int, int, int)
    finished = Signal(int, bytes)
    error = Signal(str)

    def __init__(self, timings: Timings, parent: QObject | None = None):
        super().__init__(parent)
        self._timings = timings
        self._utterance_ids = itertools.count(1)
        self._wanted = False
        self._capture: _Capture | None = None

    def start(self) -> None:
        if self._wanted:
            raise RuntimeError("the microphone is already started")
        self._wanted = True
        app = _require_application()
        permission = QMicrophonePermission()
        status = app.checkPermission(permission)
        if status == Qt.PermissionStatus.Undetermined:
            app.requestPermission(permission, self, self._on_permission_answer)
            return
        self._open_if_allowed(status)

    def request_permission(self) -> list[str]:
        app = _require_application()
        permission = QMicrophonePermission()
        status = app.checkPermission(permission)
        if status == Qt.PermissionStatus.Undetermined:
            app.requestPermission(permission, self, self._on_permission_answer)
            return []
        return [] if status == Qt.PermissionStatus.Granted else [MICROPHONE_PERMISSION]

    def stop(self) -> None:
        self._wanted = False
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.source.stateChanged.disconnect(self._on_state)
            capture.source.stop()
            capture.source.deleteLater()

    def _on_permission_answer(self, permission) -> None:
        if not self._wanted:
            return
        self._open_if_allowed(_require_application().checkPermission(permission))

    def _open_if_allowed(self, status) -> None:
        if status != Qt.PermissionStatus.Granted:
            self._fail(MICROPHONE_DENIED)
            return
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            self._fail(MICROPHONE_MISSING)
            return
        audio_format = device.preferredFormat()
        try:
            converter = PcmConverter(audio_format)
        except ValueError as problem:
            self._fail(MICROPHONE_UNREADABLE.format(reason=problem))
            return
        source = QAudioSource(device, audio_format, self)
        source.stateChanged.connect(self._on_state)
        audio_input = source.start()
        if audio_input is None:
            source.stateChanged.disconnect(self._on_state)
            source.deleteLater()
            self._fail(MICROPHONE_LOST)
            return
        self._capture = _Capture(
            source, audio_input, converter, UtteranceSegmenter(self._timings, self._utterance_ids)
        )
        audio_input.readyRead.connect(self._on_ready_read)

    def _on_ready_read(self) -> None:
        capture = self._capture
        if capture is None:
            return
        pcm = capture.converter.feed(capture.input.readAll().data())
        for event in capture.segmenter.feed_events(pcm):
            self._emit(event)

    def _emit(self, event: SegmentEvent) -> None:
        match event.kind:
            case SegmentKind.STARTED:
                self.speech_started.emit(event.utterance_id)
            case SegmentKind.SNAPSHOT:
                self.snapshot.emit(event.utterance_id, event.pcm)
            case SegmentKind.SILENCE:
                self.silence.emit(event.utterance_id, event.silence_ms, event.speech_end_ms)
            case SegmentKind.FINISHED:
                self.finished.emit(event.utterance_id, event.pcm)

    def _on_state(self, state) -> None:
        if state == QAudio.State.StoppedState:
            self._fail(MICROPHONE_LOST)

    def _fail(self, message: str) -> None:
        if not self._wanted:
            return
        self.stop()
        self.error.emit(message)


def _require_application() -> QCoreApplication:
    app = QCoreApplication.instance()
    if app is None:
        raise RuntimeError("the microphone needs a running Qt application")
    return app
