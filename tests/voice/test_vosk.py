import json
import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from open_skydive.voice.backends import BackendUnavailable, load_backend
from open_skydive.voice.backends.vosk_local import _model_path
from open_skydive.voice.endpoint import Endpoint
from open_skydive.voice.microphone import SAMPLE_BYTES, SAMPLE_RATE
from open_skydive.voice.transcription import TranscriptionError, Word


@pytest.fixture
def sdk(monkeypatch):
    module = Mock()
    monkeypatch.setitem(sys.modules, "vosk", module)
    return module


def words(text, start, end, *, partial=False):
    key = "partial_result" if partial else "result"
    return json.dumps({key: [{"word": text, "start": start, "end": end}]}, ensure_ascii=False)


def test_local_path_only_and_separate_recognizers(sdk, tmp_path):
    directory = tmp_path / "Ёжик, нефть, пласт, скважина"
    directory.mkdir()
    left, right = Mock(), Mock()
    sdk.KaldiRecognizer.side_effect = [left, right]
    for rec, answer in ((left, "да"), (right, "нет")):
        rec.AcceptWaveform.return_value = False
        rec.FinalResult.return_value = words(answer, 0.0, 0.1)
    start = load_backend("vosk", str(directory))
    first, second = start(1), start(2)
    assert second.advance(bytes(3200), final=True).text == "нет"
    assert first.advance(bytes(3200), final=True).text == "да"
    sdk.Model.assert_called_once()
    assert Path(sdk.Model.call_args.kwargs["model_path"]).samefile(directory)
    assert sdk.KaldiRecognizer.call_args_list == [call(sdk.Model.return_value, SAMPLE_RATE)] * 2
    left.SetWords.assert_called_once_with(True)
    left.SetPartialWords.assert_called_once_with(True)


@pytest.mark.skipif(sys.platform != "win32", reason="ANSI file APIs on Windows")
def test_native_path_under_cyrillic_app_folder(tmp_path, monkeypatch):
    root = tmp_path / "Документы"
    model = root / "models" / "vosk-model-small-ru"
    model.mkdir(parents=True)
    monkeypatch.chdir(root)
    path = _model_path(model)
    assert path.isascii()
    assert Path(path).samefile(model)


def test_snapshots_feed_once_replace_partials_and_submit_only_at_pause(sdk, tmp_path):
    rec = sdk.KaldiRecognizer.return_value
    rec.AcceptWaveform.side_effect = [False, True, False]
    rec.PartialResult.side_effect = [
        words("открою", 0.0, 0.2, partial=True),
        words("блок", 0.4, 0.6, partial=True),
    ]
    rec.Result.return_value = words("открой", 0.0, 0.3)
    rec.FinalResult.return_value = words("блокнот", 0.4, 0.8)
    pcm = bytes(range(250)) * (SAMPLE_RATE * SAMPLE_BYTES // 250)
    speech = load_backend("vosk", str(tmp_path))(8)
    endpoint = Endpoint()
    endpoint.begin(8, permission_open=False)
    expected = [(9600, "открою"), (9600, "открою"), (16000, "открой"), (32000, "открой блок")]
    for size, text in expected:
        update = speech.advance(pcm[:size], final=False)
        assert update.text == text
        assert endpoint.update(update) == []
    final = speech.advance(pcm, final=True)
    assert final.final
    assert final.heard_s == 1
    assert final.revision == 5
    assert final.stable == (Word("открой", 0.0, 0.3), Word("блокнот", 0.4, 0.8))
    assert final.uncertain == ()
    assert [item.text for item in endpoint.update(final)] == ["открой блокнот"]
    assert rec.AcceptWaveform.call_args_list == [
        call(pcm[:9600]),
        call(pcm[9600:16000]),
        call(pcm[16000:]),
    ]
    rec.FinalResult.assert_called_once_with()


def test_empty_result_does_not_repeat_an_endpoint(sdk, tmp_path):
    rec = sdk.KaldiRecognizer.return_value
    rec.AcceptWaveform.return_value = True
    rec.Result.return_value = words("готово", 0.0, 0.3)
    rec.FinalResult.return_value = '{"text": ""}'
    start = load_backend("vosk", str(tmp_path))
    assert start(1).advance(b"", final=True).text == ""
    rec.AcceptWaveform.assert_not_called()
    assert start(2).advance(bytes(9600), final=True).text == "готово"


def test_invalid_model_path_never_asks_the_sdk_to_find_a_model(sdk, tmp_path):
    with pytest.raises(TranscriptionError, match="SPEECH_MODEL"):
        load_backend("vosk", str(tmp_path / "нет модели"))
    sdk.Model.assert_not_called()
    sdk.Model.side_effect = RuntimeError("model error")
    with pytest.raises(TranscriptionError, match="открыть модель Vosk"):
        load_backend("vosk", str(tmp_path))


def test_missing_library_reports_a_backend_error(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "vosk", None)
    with pytest.raises(BackendUnavailable, match="Vosk"):
        load_backend("vosk", str(tmp_path))


def test_decoder_errors_do_not_escape_the_transcriber(sdk, tmp_path):
    start = load_backend("vosk", str(tmp_path))
    rec = sdk.KaldiRecognizer.return_value
    rec.AcceptWaveform.return_value = False
    rec.PartialResult.return_value = '{"partial": ""}'
    speech = start(1)
    assert speech.advance(bytes(500), final=False).text == ""
    with pytest.raises(TranscriptionError, match="неполные"):
        speech.advance(bytes(400), final=False)
    rec.FinalResult.return_value = "malformed"
    with pytest.raises(TranscriptionError, match="Vosk"):
        start(2).advance(bytes(500), final=True)
    sdk.KaldiRecognizer.side_effect = RuntimeError("decoder initialization")
    with pytest.raises(TranscriptionError, match="decoder initialization"):
        start(3)


@pytest.mark.skipif(sys.platform != "win32", reason="Vosk is bundled only on Windows")
def test_real_local_russian_model_decodes_silence_without_a_microphone():
    model = Path(__file__).resolve().parents[2] / "models" / "vosk-model-small-ru-0.22"
    if not model.is_dir():
        pytest.skip("No local Russian model installed")
    speech = load_backend("vosk", str(model))(4)
    assert speech.advance(bytes(9600), final=False).text == ""
    final = speech.advance(bytes(SAMPLE_BYTES * SAMPLE_RATE), final=True)
    assert final.final
    assert final.heard_s == 1
    assert final.text == ""
