"""Local, streaming Vosk recognition for the Windows 11 fork."""

import ctypes
import json
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

from open_skydive.voice.backends import BackendUnavailable
from open_skydive.voice.microphone import SAMPLE_BYTES, SAMPLE_RATE
from open_skydive.voice.transcription import SpeechUpdate, StartUtterance, TranscriptionError, Word


def _model_path(directory: Path) -> str:
    # Older Windows builds of Kaldi open UTF-8 bytes through the ANSI file APIs.
    # Prefer an equivalent ASCII path when the unpacked app sits under a Cyrillic directory.
    if sys.platform != "win32" or str(directory).isascii():
        return str(directory)
    if directory.is_relative_to(Path.cwd()):
        relative = directory.relative_to(Path.cwd())
        if str(relative).isascii():
            return str(relative)
    short_path = ctypes.WinDLL("kernel32").GetShortPathNameW
    short_path.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
    short_path.restype = ctypes.c_uint
    size = short_path(str(directory), None, 0)
    if size:
        buffer = ctypes.create_unicode_buffer(size)
        if 0 < short_path(str(directory), buffer, size) < size and buffer.value.isascii():
            return buffer.value
    return str(directory)


def load(model: str) -> StartUtterance:
    directory = Path(model).expanduser()
    if not model.strip() or not directory.is_dir():
        raise TranscriptionError(
            f"Папка модели Vosk не найдена ({directory.absolute()}). "
            "Укажите в SPEECH_MODEL папку распакованной модели."
        )
    try:
        vosk = import_module("vosk")
    except (ImportError, OSError) as error:
        raise BackendUnavailable(f"Не удалось загрузить библиотеку Vosk. {error}") from error
    try:
        # A model path bypasses Vosk's remote catalogue and automatic downloads.
        weights = vosk.Model(model_path=_model_path(directory))
    except Exception as error:
        raise TranscriptionError(
            f"Не удалось открыть модель Vosk в папке {directory}. "
            "Проверьте содержимое SPEECH_MODEL и при необходимости выберите путь латиницей."
        ) from error

    def start(utterance_id: int) -> VoskUtterance:
        try:
            recognizer = vosk.KaldiRecognizer(weights, SAMPLE_RATE)
            recognizer.SetWords(True)
            recognizer.SetPartialWords(True)
        except Exception as error:
            raise TranscriptionError(f"Vosk не смог начать распознавание. {error}") from error
        return VoskUtterance(utterance_id, recognizer)

    return start


def _words(payload: str, key: str = "result") -> tuple[Word, ...]:
    return tuple(
        Word(item["word"], item["start"], item["end"])
        for item in json.loads(payload).get(key, [])
        if item["word"].strip()
    )


class VoskUtterance:
    def __init__(self, utterance_id: int, recognizer: Any) -> None:
        self._id = utterance_id
        self._recognizer = recognizer
        self._offset = 0
        self._revision = 0
        self._stable: list[Word] = []
        self._partial: tuple[Word, ...] = ()

    def advance(self, pcm: bytes, *, final: bool) -> SpeechUpdate:
        if len(pcm) < self._offset or len(pcm) % SAMPLE_BYTES:
            raise TranscriptionError("Vosk получил неполные аудиоданные.")
        try:
            # Each snapshot includes all previous PCM. Vosk must see each byte only once.
            if len(pcm) > self._offset:
                if self._recognizer.AcceptWaveform(pcm[self._offset :]):
                    self._stable.extend(_words(self._recognizer.Result()))
                    self._partial = ()
                elif not final:
                    self._partial = _words(self._recognizer.PartialResult(), "partial_result")
                self._offset = len(pcm)
            if final and self._offset:
                self._stable.extend(_words(self._recognizer.FinalResult()))
                self._partial = ()
        except Exception as error:
            raise TranscriptionError(f"Ошибка распознавания Vosk. {error}") from error
        self._revision += 1
        return SpeechUpdate(
            self._id,
            self._revision,
            tuple(self._stable),
            self._partial,
            final,
            self._offset / (SAMPLE_BYTES * SAMPLE_RATE),
        )
