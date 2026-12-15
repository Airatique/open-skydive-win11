from unittest.mock import Mock

import numpy as np
import pytest

from open_skydive.voice import transcription
from open_skydive.voice.microphone import SAMPLE_RATE
from open_skydive.voice.transcription import TranscriptionError, Word


@pytest.fixture
def backend(tmp_path, monkeypatch):
    sherpa = Mock()
    monkeypatch.setattr(transcription, "import_module", lambda name: sherpa)
    for filename in ("model.int8.onnx", "tokens.txt"):
        (tmp_path / filename).touch()
    return sherpa.OfflineRecognizer.from_nemo_ctc.return_value


def test_gigaam_groups_russian_subwords_and_punctuation(tmp_path, backend):
    decode = transcription._load_decoder(f"gigaam:{tmp_path}")
    stream = backend.create_stream.return_value
    stream.result.tokens = [" ", "От", "крой", " поч", "ту", "."]
    stream.result.timestamps = [0.0, 0.04, 0.12, 0.32, 0.48, 0.6]
    audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
    assert decode(audio) == [Word("Открой", 0.0, 0.32), Word("почту.", 0.32, 0.64)]
    stream.accept_waveform.assert_called_once_with(SAMPLE_RATE, audio)
    backend.decode_stream.assert_called_once_with(stream)


def test_gigaam_handles_silence_and_reports_missing_timestamps(tmp_path, backend):
    decode = transcription._load_decoder(f"gigaam:{tmp_path}")
    result = backend.create_stream.return_value.result
    result.tokens = []
    result.timestamps = []
    audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
    assert decode(audio) == []
    result.tokens = [" да"]
    with pytest.raises(TranscriptionError, match="timestamps"):
        decode(audio)
