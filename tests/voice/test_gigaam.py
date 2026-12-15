import sys
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, call

import numpy as np
import pytest

from open_skydive.voice.backends import BackendUnavailable, load_backend
from open_skydive.voice.microphone import SAMPLE_RATE
from open_skydive.voice.transcription import TranscriptionError, Word

MODULE = "open_skydive.voice.backends.gigaam"


def result(text="", start=0.0, end=0.2):
    words = [SimpleNamespace(text=text, start=start, end=end)] if text else []
    return {"e2e": SimpleNamespace(words=words), "raw": SimpleNamespace(words=[])}


@pytest.fixture
def sdk(monkeypatch):
    sdk = Mock()
    sdk.load_model.return_value.heads = {"e2e": Mock(), "raw": Mock()}
    monkeypatch.setitem(sys.modules, "gigaam", sdk)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(from_numpy=np.asarray))
    sys.modules.pop(MODULE, None)
    yield sdk
    sys.modules.pop(MODULE, None)


def load(model="v4_rnnt"):
    return import_module(MODULE).load(model)


def test_repeated_and_skipped_snapshots_feed_each_sample_once(sdk):
    stream = sdk.GigaAMStreaming.return_value
    stream.transcribe_partial.side_effect = [result(), result("Открой")]
    stream.flush.return_value = result("Safari.", 0.3, 0.7)
    speech = load()(7)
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
    check, left, right = Mock(), Mock(), Mock()
    sdk.GigaAMStreaming.side_effect = [check, left, right]
    for stream, text in [(left, "Да."), (right, "Нет.")]:
        stream.transcribe_partial.return_value = result()
        stream.flush.return_value = result(text)
    start = load("multilingual_v2_rnnt")
    first, second = start(1), start(2)
    pcm = bytes(9600)
    first.advance(pcm, final=False)
    assert second.advance(pcm, final=True).text == "Нет."
    assert first.advance(pcm, final=True).text == "Да."
    sdk.load_model.assert_called_once_with("multilingual_v2_rnnt", device="cpu", fp16_encoder=False)
    expected = call(sdk.load_model.return_value, future_context_ms=640, word_timestamps=True)
    assert sdk.GigaAMStreaming.call_args_list == [expected, expected, expected]
    check.transcribe_partial.assert_not_called()


def test_empty_final_and_inference_failure(sdk):
    start = load()
    assert start(1).advance(b"", final=True).text == ""
    stream = sdk.GigaAMStreaming.return_value
    stream.flush.assert_not_called()
    stream.transcribe_partial.side_effect = RuntimeError("decoder failed")
    with pytest.raises(TranscriptionError, match="decoder failed"):
        start(2).advance(bytes(9600), final=True)


def test_an_unknown_checkpoint_fails_at_load_with_its_name(sdk):
    sdk.load_model.side_effect = ValueError("unknown model")

    with pytest.raises(TranscriptionError, match="GigaAM checkpoint mlx-community/x: unknown"):
        load("mlx-community/x")


def test_a_model_without_a_punctuated_head_fails_at_load(sdk):
    sdk.load_model.return_value.heads = {"raw": Mock()}

    with pytest.raises(TranscriptionError, match="v4_ctc has no e2e head"):
        load("v4_ctc")


def test_a_model_that_cannot_stream_fails_at_load(sdk):
    sdk.GigaAMStreaming.side_effect = ValueError("Streaming requires Conv1d subsampling.")

    with pytest.raises(TranscriptionError, match="Conv1d subsampling"):
        load("v3_e2e_rnnt")


def test_a_missing_sdk_names_the_install_command(monkeypatch):
    monkeypatch.setitem(sys.modules, "gigaam", None)
    sys.modules.pop(MODULE, None)

    with pytest.raises(BackendUnavailable, match="needs gigaam. Run: uv sync --extra gigaam"):
        load_backend("gigaam", "v4_rnnt")
