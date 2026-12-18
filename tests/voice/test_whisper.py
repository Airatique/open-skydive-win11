# Modified for the Windows 11 fork to test mocked Whisper without Apple MLX.
import sys
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from open_skydive.voice.backends import BackendUnavailable, load_backend
from open_skydive.voice.microphone import SAMPLE_RATE
from open_skydive.voice.transcription import TranscriptionError, Word

MODULE = "open_skydive.voice.backends.whisper"
MODEL = "mlx-community/whisper-large-v3-turbo"
pytestmark = pytest.mark.usefixtures("mlx_for_fake_models")


def segments(*words):
    return {
        "segments": [
            {"words": [{"word": text, "start": start, "end": end} for text, start, end in words]}
        ]
    }


@pytest.fixture
def whisper(monkeypatch):
    whisper = Mock()
    holder = Mock()
    monkeypatch.setitem(sys.modules, "mlx_whisper", whisper)
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe", SimpleNamespace(ModelHolder=holder))
    sys.modules.pop(MODULE, None)
    whisper.holder = holder
    yield whisper
    sys.modules.pop(MODULE, None)


def pcm_of(seconds):
    return bytes(2 * round(seconds * SAMPLE_RATE))


def test_load_reads_the_weights_before_the_first_utterance(whisper):
    import_module(MODULE).load(MODEL)

    whisper.holder.get_model.assert_called_once()
    assert whisper.holder.get_model.call_args.args[0] == MODEL
    whisper.transcribe.assert_not_called()


def test_a_checkpoint_that_cannot_load_fails_at_load_with_its_name(whisper):
    whisper.holder.get_model.side_effect = OSError("repository not found")

    with pytest.raises(TranscriptionError, match=f"Whisper checkpoint {MODEL}: repository"):
        import_module(MODULE).load(MODEL)


def test_segment_words_become_stripped_timed_words(whisper):
    whisper.transcribe.return_value = segments(
        (" Покажи", 0.0, 0.4), (" встречи", 0.4, 0.9), (" ", 0.9, 0.9), (" завтра.", 1.0, 1.5)
    )
    decoder = import_module(MODULE).WhisperDecoder(MODEL)

    words = decoder(np.zeros(SAMPLE_RATE, dtype=np.float32))

    assert words == [Word("Покажи", 0.0, 0.4), Word("встречи", 0.4, 0.9), Word("завтра.", 1.0, 1.5)]
    options = whisper.transcribe.call_args.kwargs
    assert options["path_or_hf_repo"] == MODEL
    assert options["word_timestamps"] is True
    assert options["condition_on_previous_text"] is False


def test_two_snapshots_that_agree_make_the_words_stable(whisper):
    whisper.transcribe.side_effect = [
        segments((" Open", 0.0, 0.4), (" Calendar", 0.4, 0.9)),
        segments((" Open", 0.0, 0.4), (" Calendar", 0.4, 0.9), (" now.", 1.0, 1.3)),
    ]
    speech = import_module(MODULE).load(MODEL)(3)

    speech.advance(pcm_of(1.0), final=False)
    update = speech.advance(pcm_of(1.5), final=False)

    assert update.stable_text == "Open Calendar"
    assert update.text == "Open Calendar now."


def test_an_inference_failure_becomes_a_transcription_error(whisper):
    whisper.transcribe.side_effect = RuntimeError("metal out of memory")
    decoder = import_module(MODULE).WhisperDecoder(MODEL)

    with pytest.raises(TranscriptionError, match="metal out of memory"):
        decoder(np.zeros(SAMPLE_RATE, dtype=np.float32))


def test_a_missing_library_names_the_install_command(monkeypatch):
    monkeypatch.setitem(sys.modules, "mlx_whisper", None)
    sys.modules.pop(MODULE, None)

    with pytest.raises(BackendUnavailable, match="needs mlx_whisper. Run: uv sync --extra whisper"):
        load_backend("whisper", MODEL)
