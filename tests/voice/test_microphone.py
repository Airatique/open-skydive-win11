import subprocess
import sys
from dataclasses import replace
from typing import ClassVar

import numpy as np
import pytest
import webrtcvad
from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtMultimedia import QAudio, QAudioFormat

from open_skydive.settings import Timings
from open_skydive.voice import microphone
from open_skydive.voice.microphone import (
    FRAME_BYTES,
    FRAME_MS,
    MIN_SPEECH_FRAMES,
    PREROLL_FRAMES,
    SAMPLE_RATE,
    Microphone,
    PcmConverter,
    SegmentKind,
    UtteranceSegmenter,
)

SAMPLE_FORMAT = QAudioFormat.SampleFormat

TIMINGS = Timings(
    snapshot_interval_ms=300,
    pause_snapshot_ms=90,
    correction_pause_ms=150,
    complete_pause_ms=200,
    uncertain_pause_ms=400,
    end_pause_ms=700,
    draft_min_words=3,
    draft_interval_ms=350,
    observe_wait_ms=50,
)
SNAPSHOT_FRAMES = 10
PAUSE_SNAPSHOT_FRAMES = 3
END_PAUSE_FRAMES = 24
LEAD_FRAMES = 17
HANGOVER_FRAMES = 4


def make_format(sample_format, channels, rate):
    audio_format = QAudioFormat()
    audio_format.setSampleFormat(sample_format)
    audio_format.setChannelCount(channels)
    audio_format.setSampleRate(rate)
    return audio_format


def speech_like(milliseconds, rate=SAMPLE_RATE):
    t = np.arange(rate * milliseconds // 1000) / rate
    harmonics = ((140, 9000), (280, 7000), (560, 5000), (1120, 3000), (2240, 1500))
    wave = sum(np.sin(2 * np.pi * freq * t) * amp for freq, amp in harmonics)
    return (wave * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t))).astype("<i2")


def silence(milliseconds, rate=SAMPLE_RATE):
    return np.zeros(rate * milliseconds // 1000, dtype="<i2")


PAUSE = silence(TIMINGS.end_pause_ms + 300)


def pcm(*parts):
    return np.concatenate(parts).tobytes()


def split(data, size):
    return [data[i : i + size] for i in range(0, len(data), size)]


def encode(samples, sample_format, channels):
    mono = samples.astype(np.float64) / 32768
    interleaved = np.repeat(mono[:, None], channels, axis=1)
    if sample_format == SAMPLE_FORMAT.Float:
        return interleaved.astype("<f4").tobytes()
    if sample_format == SAMPLE_FORMAT.Int32:
        return (interleaved * 2**31).clip(-(2**31), 2**31 - 1).astype("<i4").tobytes()
    if sample_format == SAMPLE_FORMAT.Int16:
        return (interleaved * 32768).clip(-32768, 32767).astype("<i2").tobytes()
    return ((interleaved * 128).clip(-128, 127) + 128).astype("u1").tobytes()


def run_segmenter(chunks):
    return [event.pcm for event in run_events(chunks) if event.kind is SegmentKind.FINISHED]


@pytest.mark.parametrize("sample_format", [SAMPLE_FORMAT.Float, SAMPLE_FORMAT.Int32])
@pytest.mark.parametrize("rate", [48000, 44100])
@pytest.mark.parametrize("chunk", [7, 480])
def test_conversion_does_not_depend_on_where_callbacks_split_the_stream(sample_format, rate, chunk):
    audio_format = make_format(sample_format, 2, rate)
    stream = encode(speech_like(40, rate), sample_format, 2)

    whole = PcmConverter(audio_format).feed(stream)
    converter = PcmConverter(audio_format)
    pieces = b"".join(converter.feed(part) for part in split(stream, chunk))

    assert pieces == whole


@pytest.mark.parametrize(
    ("sample_format", "rate", "channels"),
    [
        (SAMPLE_FORMAT.Float, 48000, 2),
        (SAMPLE_FORMAT.Int32, 44100, 1),
        (SAMPLE_FORMAT.Int16, 16000, 1),
        (SAMPLE_FORMAT.UInt8, 8000, 2),
    ],
)
def test_conversion_gives_16_khz_mono_with_the_same_length_and_tone(sample_format, rate, channels):
    source = speech_like(1000, rate)
    audio_format = make_format(sample_format, channels, rate)

    converted = np.frombuffer(
        PcmConverter(audio_format).feed(encode(source, sample_format, channels)), dtype="<i2"
    )

    assert abs(len(converted) - SAMPLE_RATE) <= 2
    reference = speech_like(1000)[: len(converted)].astype(np.float64)
    tolerance = 1500 if sample_format == SAMPLE_FORMAT.UInt8 else 700
    assert np.abs(converted[100:-100] - reference[100:-100]).max() < tolerance


def test_conversion_keeps_a_half_frame_until_the_rest_arrives():
    audio_format = make_format(SAMPLE_FORMAT.Int16, 2, 16000)
    converter = PcmConverter(audio_format)
    frame = np.array([1000, 3000], dtype="<i2").tobytes()

    first = converter.feed(frame[:3])
    second = converter.feed(frame[3:])

    assert first == b""
    assert np.frombuffer(second, dtype="<i2").tolist() == [2000]


def test_conversion_rejects_a_format_it_cannot_read():
    with pytest.raises(ValueError, match="sample format"):
        PcmConverter(make_format(SAMPLE_FORMAT.Unknown, 1, 16000))


def test_a_steady_hum_gives_no_utterance():
    t = np.arange(SAMPLE_RATE * 5) / SAMPLE_RATE
    hum = ((np.sin(2 * np.pi * 120 * t) + np.sin(2 * np.pi * 240 * t)) * 2400).astype("<i2")

    assert run_segmenter(split(pcm(hum, PAUSE), 960)) == []


def test_the_vad_runs_at_its_strictest_level():
    assert microphone.VAD_AGGRESSIVENESS == 3


def test_silence_gives_no_utterance():
    assert run_segmenter(split(pcm(silence(3000)), 1000)) == []


def test_one_utterance_comes_out_after_the_pause():
    stream = pcm(silence(500), speech_like(1000), PAUSE)

    found = run_segmenter(split(stream, 1000))

    assert len(found) == 1
    assert len(found[0]) % 2 == 0
    assert len(found[0]) >= len(speech_like(1000).tobytes())


def test_the_utterance_waits_for_the_pause():
    stream = pcm(silence(500), speech_like(1000), silence(TIMINGS.end_pause_ms // 3))

    assert run_segmenter(split(stream, 1000)) == []


@pytest.mark.parametrize("chunk", [1, 2, 7, 959, 960, 961, 4001])
def test_utterances_do_not_depend_on_where_callbacks_split_the_stream(chunk):
    stream = pcm(silence(300), speech_like(900), PAUSE, speech_like(700), PAUSE)

    assert run_segmenter(split(stream, chunk)) == run_segmenter([stream])


def test_two_utterances_come_out_in_order():
    first, second = speech_like(1000), speech_like(600)
    stream = pcm(silence(300), first, PAUSE, second, PAUSE)

    found = run_segmenter(split(stream, 1000))

    assert len(found) == 2
    assert len(found[0]) > len(found[1])
    assert len(found[0]) >= len(first.tobytes())
    assert len(found[1]) >= len(second.tobytes())


def test_a_click_shorter_than_speech_is_dropped():
    stream = pcm(silence(300), speech_like(FRAME_MS), PAUSE)

    assert run_segmenter(split(stream, 1000)) == []


def test_a_pause_shorter_than_the_end_pause_keeps_one_utterance():
    short_gap = silence(TIMINGS.end_pause_ms // 4)
    stream = pcm(speech_like(800), short_gap, speech_like(800), PAUSE)

    assert len(run_segmenter(split(stream, 1000))) == 1


class FakeInput(QObject):
    readyRead = Signal()

    def __init__(self):
        super().__init__()
        self.pending = b""

    def push(self, data):
        self.pending += data
        self.readyRead.emit()

    def readAll(self):
        data, self.pending = self.pending, b""
        return QByteArray(data)


class FakeSource(QObject):
    stateChanged = Signal(object)
    created: ClassVar[list] = []

    def __init__(self, device, audio_format, parent=None):
        super().__init__(parent)
        self.input = FakeInput()
        self.stopped = False
        self.deleted = False
        self.failure = QAudio.Error.NoError
        FakeSource.created.append(self)

    def start(self):
        return self.input

    def stop(self):
        self.stopped = True

    def deleteLater(self):
        self.deleted = True

    def error(self):
        return self.failure

    def fail(self, failure):
        self.failure = failure
        self.stateChanged.emit(QAudio.State.StoppedState)


class FakeDevice:
    def __init__(self, null=False):
        self.null = null

    def isNull(self):
        return self.null

    def preferredFormat(self):
        return make_format(SAMPLE_FORMAT.Int16, 1, 16000)


class FakeApplication:
    def __init__(self, status):
        self.status = status
        self.requests = []

    def checkPermission(self, permission):
        return self.status

    def requestPermission(self, permission, context, callback):
        self.requests.append(callback)


@pytest.fixture
def audio(monkeypatch):
    FakeSource.created = []
    state = {"device": FakeDevice(), "app": FakeApplication(Qt.PermissionStatus.Granted)}

    class FakeDevices:
        @staticmethod
        def defaultAudioInput():
            return state["device"]

    class FakeCore:
        @staticmethod
        def instance():
            return state["app"]

    monkeypatch.setattr(microphone, "QAudioSource", FakeSource)
    monkeypatch.setattr(microphone, "QMediaDevices", FakeDevices)
    monkeypatch.setattr(microphone, "QCoreApplication", FakeCore)
    return state


def collect(mic):
    seen = {"utterance": [], "error": []}
    mic.finished.connect(lambda _, data: seen["utterance"].append(data))
    mic.error.connect(seen["error"].append)
    return seen


def test_the_microphone_emits_each_spoken_utterance_once_in_order(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)
    stream = pcm(silence(300), speech_like(1000), PAUSE, speech_like(600), PAUSE)

    mic.start()
    for part in split(stream, 1111):
        FakeSource.created[0].input.push(part)

    assert len(seen["utterance"]) == 2
    assert seen["error"] == []


def test_the_microphone_signals_speech_start_once_per_utterance_before_the_utterance(audio):
    mic = Microphone(TIMINGS)
    order = []
    mic.speech_started.connect(lambda _: order.append("started"))
    mic.finished.connect(lambda *_: order.append("finished"))
    stream = pcm(silence(300), speech_like(1000), PAUSE, speech_like(600), PAUSE)

    mic.start()
    for part in split(stream, 1111):
        FakeSource.created[0].input.push(part)

    assert order == ["started", "finished", "started", "finished"]


def test_the_microphone_stays_quiet_for_silence(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    started = []
    mic.speech_started.connect(started.append)

    mic.start()
    FakeSource.created[0].input.push(pcm(silence(3000)))

    assert seen["utterance"] == []
    assert started == []


def test_muting_mid_utterance_drops_the_partial_utterance(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    source = FakeSource.created[0]
    source.input.push(pcm(silence(200), speech_like(600)))
    mic.stop()
    source.input.push(pcm(speech_like(600), PAUSE))

    assert seen["utterance"] == []
    assert source.stopped


def test_speech_before_a_restart_never_joins_the_next_utterance(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    FakeSource.created[0].input.push(pcm(speech_like(600)))
    mic.stop()
    mic.start()
    FakeSource.created[1].input.push(pcm(silence(200), speech_like(1000), PAUSE))

    assert len(seen["utterance"]) == 1
    assert len(seen["utterance"][0]) <= len(pcm(silence(200), speech_like(1000), PAUSE))


def test_repeated_start_and_stop_leave_at_most_one_live_source(audio):
    mic = Microphone(TIMINGS)

    for _ in range(5):
        mic.start()
        mic.stop()

    live = [source for source in FakeSource.created if not source.deleted]
    assert len(FakeSource.created) == 5
    assert live == []


def test_a_running_microphone_holds_exactly_one_live_source(audio):
    mic = Microphone(TIMINGS)

    mic.start()
    mic.stop()
    mic.start()

    assert [source.deleted for source in FakeSource.created] == [True, False]


def test_device_loss_deletes_the_source(audio):
    mic = Microphone(TIMINGS)

    mic.start()
    FakeSource.created[0].fail(QAudio.Error.IOError)

    assert FakeSource.created[0].deleted


def test_stop_then_start_drops_speech_that_began_before_the_stop(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    FakeSource.created[0].input.push(pcm(silence(200), speech_like(600)))
    mic.stop()
    mic.start()
    FakeSource.created[1].input.push(pcm(PAUSE, PAUSE))

    assert seen["utterance"] == []


def test_a_denied_permission_emits_one_readable_error(audio):
    audio["app"] = FakeApplication(Qt.PermissionStatus.Denied)
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()

    assert len(seen["error"]) == 1
    assert "Microphone" in seen["error"][0]
    assert FakeSource.created == []


def test_an_undetermined_permission_starts_capture_after_the_user_allows_it(audio):
    audio["app"] = FakeApplication(Qt.PermissionStatus.Undetermined)
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    assert FakeSource.created == []
    audio["app"].status = Qt.PermissionStatus.Granted
    audio["app"].requests[0](object())

    assert len(FakeSource.created) == 1
    assert seen["error"] == []


def test_an_undetermined_permission_answered_after_stop_starts_nothing(audio):
    audio["app"] = FakeApplication(Qt.PermissionStatus.Undetermined)
    mic = Microphone(TIMINGS)

    mic.start()
    mic.stop()
    audio["app"].status = Qt.PermissionStatus.Granted
    audio["app"].requests[0](object())

    assert FakeSource.created == []


def test_an_undetermined_permission_that_is_refused_emits_one_error(audio):
    audio["app"] = FakeApplication(Qt.PermissionStatus.Undetermined)
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    audio["app"].status = Qt.PermissionStatus.Denied
    audio["app"].requests[0](object())

    assert len(seen["error"]) == 1


def test_no_input_device_emits_one_readable_error(audio):
    audio["device"] = FakeDevice(null=True)
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()

    assert len(seen["error"]) == 1
    assert "microphone" in seen["error"][0].lower()


@pytest.mark.parametrize("failure", [QAudio.Error.IOError, QAudio.Error.FatalError])
def test_device_loss_emits_one_readable_error_and_stops_capture(audio, failure):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    source = FakeSource.created[0]
    source.fail(failure)
    source.fail(failure)

    assert len(seen["error"]) == 1
    assert source.stopped


def test_data_arriving_after_device_loss_emits_nothing(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    source = FakeSource.created[0]
    source.fail(QAudio.Error.IOError)
    source.input.push(pcm(speech_like(1000), PAUSE))

    assert seen["utterance"] == []


def test_the_microphone_can_start_again_after_a_failure(audio):
    mic = Microphone(TIMINGS)
    seen = collect(mic)

    mic.start()
    FakeSource.created[0].fail(QAudio.Error.IOError)
    mic.start()
    FakeSource.created[1].input.push(pcm(speech_like(1000), PAUSE))

    assert len(seen["error"]) == 1
    assert len(seen["utterance"]) == 1


def test_starting_twice_fails_loud(audio):
    mic = Microphone(TIMINGS)

    mic.start()

    with pytest.raises(RuntimeError, match="already"):
        mic.start()


def test_the_voice_module_loads_without_any_mac_framework():
    code = (
        "import sys, open_skydive.voice.microphone;"
        "banned = {'AppKit', 'Foundation', 'AVFoundation', 'CoreAudio', 'objc'};"
        "sys.exit(0 if not banned & set(sys.modules) else 1)"
    )

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr


def run_events(chunks, timings=TIMINGS, utterance_ids=None):
    segmenter = UtteranceSegmenter(timings, utterance_ids)
    found = []
    for chunk in chunks:
        found.extend(segmenter.feed_events(chunk))
    return found


def speech_frames(count):
    return np.concatenate(
        [speech_like((count - HANGOVER_FRAMES) * FRAME_MS), silent_frames(HANGOVER_FRAMES)]
    )


def silent_frames(count):
    return silence(count * FRAME_MS)


def voiced_frames(stream):
    vad = webrtcvad.Vad(microphone.VAD_AGGRESSIVENESS)
    data = stream.tobytes()
    return sum(vad.is_speech(chunk, SAMPLE_RATE) for chunk in split(data, FRAME_BYTES))


def trace(stream, timings=TIMINGS):
    segmenter = UtteranceSegmenter(timings)
    data = stream.tobytes() if isinstance(stream, np.ndarray) else stream
    found = []
    for index, chunk in enumerate(split(data, FRAME_BYTES)):
        found.extend((index, event) for event in segmenter.feed_events(chunk))
    return found


def of_kind(events, kind):
    return [(index, event) for index, event in events if event.kind is kind]


def at(events, kind):
    return [index for index, _ in of_kind(events, kind)]


def silence_values(events):
    return [event.silence_ms for _, event in of_kind(events, SegmentKind.SILENCE)]


def frames_in(event):
    return len(event.pcm) // FRAME_BYTES


def timings_with(**changes):
    return replace(TIMINGS, **changes)


@pytest.mark.parametrize("count", [10, 12, 35])
def test_the_speech_helper_gives_exactly_that_many_voiced_frames(count):
    assert voiced_frames(speech_frames(count)) == count


def test_a_long_speech_gives_a_snapshot_after_every_interval_of_new_audio():
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(35)])

    events = trace(stream)

    first_speech = LEAD_FRAMES
    assert at(events, SegmentKind.STARTED) == [first_speech + MIN_SPEECH_FRAMES - 1]
    assert at(events, SegmentKind.SNAPSHOT) == [
        first_speech + SNAPSHOT_FRAMES * n - 1 for n in (1, 2, 3)
    ]


def test_a_snapshot_carries_the_whole_utterance_so_far_with_the_preroll():
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(35)])

    events = trace(stream)

    snapshots = [event for _, event in of_kind(events, SegmentKind.SNAPSHOT)]
    assert [frames_in(event) for event in snapshots] == [
        PREROLL_FRAMES + SNAPSHOT_FRAMES * n for n in (1, 2, 3)
    ]
    audio = stream.tobytes()
    start = (LEAD_FRAMES - PREROLL_FRAMES) * FRAME_BYTES
    for event in snapshots:
        assert event.pcm == audio[start : start + len(event.pcm)]


def test_continuous_speech_gives_no_silence_events():
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(35)])

    assert of_kind(trace(stream), SegmentKind.SILENCE) == []


def test_the_pause_snapshot_fires_once_when_the_silent_run_reaches_the_pause():
    speech = 12
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(speech), silent_frames(30)])

    events = trace(stream)

    first_silent = LEAD_FRAMES + speech
    assert at(events, SegmentKind.SNAPSHOT) == [
        LEAD_FRAMES + SNAPSHOT_FRAMES - 1,
        first_silent + PAUSE_SNAPSHOT_FRAMES - 1,
    ]


def test_the_pause_snapshot_carries_all_audio_up_to_the_end_of_the_pause():
    speech = 12
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(speech), silent_frames(30)])

    snapshots = of_kind(trace(stream), SegmentKind.SNAPSHOT)

    assert frames_in(snapshots[-1][1]) == PREROLL_FRAMES + speech + PAUSE_SNAPSHOT_FRAMES


def test_no_snapshot_fires_during_a_long_silence():
    stream = np.concatenate(
        [silent_frames(LEAD_FRAMES), speech_frames(12), silent_frames(END_PAUSE_FRAMES + 5)]
    )

    events = trace(stream)

    assert len(of_kind(events, SegmentKind.SNAPSHOT)) == 2


def test_a_pause_with_no_speech_since_the_last_snapshot_gives_no_pause_snapshot():
    stream = np.concatenate(
        [silent_frames(LEAD_FRAMES), speech_frames(SNAPSHOT_FRAMES), silent_frames(30)]
    )

    events = trace(stream)

    assert at(events, SegmentKind.SNAPSHOT) == [LEAD_FRAMES + SNAPSHOT_FRAMES - 1]


def test_each_pause_gives_its_own_pause_snapshot_when_speech_comes_between():
    stream = np.concatenate(
        [
            silent_frames(LEAD_FRAMES),
            speech_frames(10),
            silent_frames(5),
            speech_frames(10),
            silent_frames(5),
        ]
    )

    events = trace(stream, timings_with(snapshot_interval_ms=3000))

    first_pause = LEAD_FRAMES + 10 + PAUSE_SNAPSHOT_FRAMES - 1
    second_pause = LEAD_FRAMES + 10 + 5 + 10 + PAUSE_SNAPSHOT_FRAMES - 1
    assert at(events, SegmentKind.SNAPSHOT) == [first_pause, second_pause]


def test_every_silent_frame_gives_the_silent_run_and_resumed_speech_gives_zero():
    stream = np.concatenate(
        [
            silent_frames(LEAD_FRAMES),
            speech_frames(10),
            silent_frames(5),
            speech_frames(10),
            silent_frames(2),
        ]
    )

    events = trace(stream)

    assert silence_values(events) == [30, 60, 90, 120, 150, 0, 30, 60]
    first_silent = LEAD_FRAMES + 10
    assert at(events, SegmentKind.SILENCE)[:6] == list(range(first_silent, first_silent + 5)) + [
        first_silent + 5
    ]


def test_a_silence_event_carries_where_the_speech_before_it_ended():
    stream = np.concatenate(
        [
            silent_frames(LEAD_FRAMES),
            speech_frames(10),
            silent_frames(3),
            speech_frames(10),
            silent_frames(2),
        ]
    )

    events = of_kind(trace(stream), SegmentKind.SILENCE)

    first_end_ms = (PREROLL_FRAMES + 10) * FRAME_MS
    second_end_ms = (PREROLL_FRAMES + 10 + 3 + 10) * FRAME_MS
    assert [event.speech_end_ms for _, event in events] == [
        first_end_ms,
        first_end_ms,
        first_end_ms,
        (PREROLL_FRAMES + 10 + 3 + 1) * FRAME_MS,
        second_end_ms,
        second_end_ms,
    ]


def test_silence_before_the_utterance_starts_gives_no_silence_event():
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_like(FRAME_MS), silent_frames(30)])

    assert trace(stream) == []


def test_the_utterance_finishes_on_the_frame_that_reaches_the_end_pause():
    speech = 12
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(speech), silent_frames(40)])

    events = trace(stream)

    first_silent = LEAD_FRAMES + speech
    assert at(events, SegmentKind.FINISHED) == [first_silent + END_PAUSE_FRAMES - 1]
    assert silence_values(events)[-1] == END_PAUSE_FRAMES * FRAME_MS


def test_the_finished_event_carries_the_whole_utterance_audio():
    speech = 12
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(speech), silent_frames(40)])

    events = trace(stream)

    (finished,) = [event for _, event in of_kind(events, SegmentKind.FINISHED)]
    start = (LEAD_FRAMES - PREROLL_FRAMES) * FRAME_BYTES
    end = (LEAD_FRAMES + speech + END_PAUSE_FRAMES) * FRAME_BYTES
    assert finished.pcm == stream.tobytes()[start:end]


def test_the_utterance_ends_after_finishing_and_a_next_one_starts_fresh():
    stream = np.concatenate(
        [
            silent_frames(LEAD_FRAMES),
            speech_frames(12),
            silent_frames(END_PAUSE_FRAMES + PREROLL_FRAMES),
            speech_frames(12),
            silent_frames(END_PAUSE_FRAMES),
        ]
    )

    events = trace(stream)

    finished = [event for _, event in of_kind(events, SegmentKind.FINISHED)]
    assert len(finished) == 2
    assert frames_in(finished[0]) == frames_in(finished[1])
    assert len(of_kind(events, SegmentKind.STARTED)) == 2


def test_events_in_one_utterance_share_an_identity_and_the_next_utterance_has_another():
    stream = np.concatenate(
        [
            silent_frames(LEAD_FRAMES),
            speech_frames(12),
            silent_frames(END_PAUSE_FRAMES + PREROLL_FRAMES),
            speech_frames(12),
            silent_frames(END_PAUSE_FRAMES),
        ]
    )

    events = run_events([stream.tobytes()], utterance_ids=iter([7, 9]))

    ids = [event.utterance_id for event in events]
    assert set(ids) == {7, 9}
    assert ids == sorted(ids)


def test_a_threshold_that_is_not_a_multiple_of_a_frame_rounds_up():
    timings = timings_with(snapshot_interval_ms=310, pause_snapshot_ms=100, end_pause_ms=250)
    speech = 12
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(speech), silent_frames(20)])

    events = trace(stream, timings)

    first_silent = LEAD_FRAMES + speech
    assert at(events, SegmentKind.SNAPSHOT) == [LEAD_FRAMES + 11 - 1, first_silent + 4 - 1]
    assert at(events, SegmentKind.FINISHED) == [first_silent + 9 - 1]


def test_a_threshold_that_is_a_multiple_of_a_frame_does_not_round_up():
    timings = timings_with(snapshot_interval_ms=300, pause_snapshot_ms=90, end_pause_ms=720)
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_frames(12), silent_frames(40)])

    events = trace(stream, timings)

    assert at(events, SegmentKind.FINISHED) == [LEAD_FRAMES + 12 + 24 - 1]


def test_a_blip_shorter_than_the_minimum_speech_emits_nothing():
    stream = np.concatenate([silent_frames(LEAD_FRAMES), speech_like(FRAME_MS), silent_frames(40)])

    assert voiced_frames(stream) == MIN_SPEECH_FRAMES - 1
    assert trace(stream) == []


def test_events_do_not_depend_on_where_callbacks_split_the_stream():
    stream = pcm(silence(300), speech_like(900), silent_frames(5), speech_like(700), PAUSE)

    assert run_events(split(stream, 7)) == run_events([stream])


def test_the_microphone_signals_carry_the_segment_events_in_order(audio):
    mic = Microphone(TIMINGS)
    order = []
    mic.speech_started.connect(lambda uid: order.append(("started", uid)))
    mic.snapshot.connect(lambda uid, data: order.append(("snapshot", uid, len(data))))
    mic.silence.connect(lambda uid, ms, end_ms: order.append(("silence", uid, ms, end_ms)))
    mic.finished.connect(lambda uid, data: order.append(("finished", uid, len(data))))
    stream = pcm(silent_frames(LEAD_FRAMES), speech_frames(12), silent_frames(END_PAUSE_FRAMES))

    mic.start()
    for part in split(stream, 1111):
        FakeSource.created[0].input.push(part)

    kinds = [entry[0] for entry in order]
    assert kinds[0] == "started"
    assert kinds[-2:] == ["silence", "finished"]
    assert kinds.count("snapshot") == 2
    assert kinds.count("finished") == 1
    assert len({entry[1] for entry in order}) == 1
    assert [entry[2:] for entry in order if entry[0] == "silence"][-1] == (
        END_PAUSE_FRAMES * FRAME_MS,
        (PREROLL_FRAMES + 12) * FRAME_MS,
    )
    finished_size = next(entry[2] for entry in order if entry[0] == "finished")
    assert finished_size == (PREROLL_FRAMES + 12 + END_PAUSE_FRAMES) * FRAME_BYTES


def test_the_microphone_snapshot_signal_carries_the_whole_utterance_so_far(audio):
    mic = Microphone(TIMINGS)
    snapshots, finished = [], []
    mic.snapshot.connect(lambda uid, data: snapshots.append(data))
    mic.finished.connect(lambda uid, data: finished.append(data))

    mic.start()
    for part in split(pcm(silence(200), speech_like(1000), PAUSE), 1111):
        FakeSource.created[0].input.push(part)

    assert len(snapshots) >= 2
    assert all(finished[0].startswith(data) for data in snapshots)
    assert [len(data) for data in snapshots] == sorted(len(data) for data in snapshots)


def test_utterance_identity_stays_unique_across_a_restart(audio):
    mic = Microphone(TIMINGS)
    identified = []
    mic.finished.connect(lambda uid, data: identified.append(uid))

    mic.start()
    FakeSource.created[0].input.push(pcm(speech_like(1000), PAUSE))
    mic.stop()
    mic.start()
    FakeSource.created[1].input.push(pcm(speech_like(1000), PAUSE))

    assert len(identified) == 2
    assert identified[0] != identified[1]


@pytest.mark.parametrize(
    ("status", "missing", "requests"),
    [
        (Qt.PermissionStatus.Granted, [], 0),
        (Qt.PermissionStatus.Denied, ["Microphone"], 0),
        (Qt.PermissionStatus.Undetermined, [], 1),
    ],
)
def test_request_permission_asks_only_when_undetermined_and_names_a_denial(
    audio, status, missing, requests
):
    audio["app"] = FakeApplication(status)
    mic = Microphone(TIMINGS)

    assert mic.request_permission() == missing
    assert len(audio["app"].requests) == requests
    assert FakeSource.created == []
