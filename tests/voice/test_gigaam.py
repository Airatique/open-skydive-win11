from types import SimpleNamespace
from unittest.mock import Mock, call

import numpy as np
import pytest

from open_skydive.voice import transcription
from open_skydive.voice.microphone import SAMPLE_RATE
from open_skydive.voice.transcription import GIGAAM_MODEL, TranscriptionError, Word


def result(text="", start=0.0, end=0.2):
    words = [SimpleNamespace(text=text, start=start, end=end)] if text else []
    return {"e2e": SimpleNamespace(words=words), "raw": SimpleNamespace(words=[])}


@pytest.fixture
def sdk(monkeypatch):
    sdk = Mock()
    modules = {"gigaam": sdk, "torch": SimpleNamespace(from_numpy=np.asarray)}
    monkeypatch.setattr(transcription, "import_module", modules.__getitem__)
    return sdk


def test_repeated_and_skipped_snapshots_feed_each_sample_once(sdk):
    stream = sdk.GigaAMStreaming.return_value
    stream.transcribe_partial.side_effect = [result(), result("Открой")]
    stream.flush.return_value = result("Safari.", 0.3, 0.7)
    start = transcription._load_backend(GIGAAM_MODEL)
    speech = start(7)
    pcm = np.arange(SAMPLE_RATE, dtype="<i2").tobytes()
    first = speech.advance(pcm[:9600], final=False)
    assert first.stable == ()
    assert first.heard_s == 0.3
    speech.advance(pcm[:9600], final=False)
    assert speech.advance(pcm, final=False).stable_text == "Открой"
    final = speech.advance(pcm, final=True)
    assert final.final
    assert final.revision == 4
    assert final.heard_s == 1
    assert final.stable == (Word("Открой", 0.0, 0.2), Word("Safari.", 0.3, 0.7))
    assert final.text == "Открой Safari."
    packets = [item.args[0] for item in stream.transcribe_partial.call_args_list]
    assert [len(packet) for packet in packets] == [4800, 11200]
    np.testing.assert_array_equal(np.concatenate(packets), np.arange(SAMPLE_RATE) / 32768)
    stream.flush.assert_called_once_with()


def test_interleaved_utterances_share_weights_but_keep_separate_state(sdk):
    left, right = Mock(), Mock()
    sdk.GigaAMStreaming.side_effect = [left, right]
    for stream, text in [(left, "Да."), (right, "Нет.")]:
        stream.transcribe_partial.return_value = result()
        stream.flush.return_value = result(text)
    start = transcription._load_backend(GIGAAM_MODEL)
    first, second = start(1), start(2)
    pcm = bytes(9600)
    first.advance(pcm, final=False)
    assert second.advance(pcm, final=True).text == "Нет."
    assert first.advance(pcm, final=True).text == "Да."
    sdk.load_model.assert_called_once_with("v4_rnnt", device="cpu", fp16_encoder=False)
    expected = call(sdk.load_model.return_value, future_context_ms=640, word_timestamps=True)
    assert sdk.GigaAMStreaming.call_args_list == [expected, expected]


def test_empty_final_and_inference_failure(sdk):
    start = transcription._load_backend(GIGAAM_MODEL)
    assert start(1).advance(b"", final=True).text == ""
    stream = sdk.GigaAMStreaming.return_value
    stream.flush.assert_not_called()
    stream.transcribe_partial.side_effect = RuntimeError("decoder failed")
    with pytest.raises(TranscriptionError, match="decoder failed"):
        start(2).advance(bytes(9600), final=True)
