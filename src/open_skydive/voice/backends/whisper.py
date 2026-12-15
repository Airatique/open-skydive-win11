import mlx.core as mx
import mlx_whisper
import numpy as np
from mlx_whisper.transcribe import ModelHolder

from open_skydive.voice.transcription import (
    StartUtterance,
    TranscriptionError,
    Utterance,
    Word,
)


def load(model: str) -> StartUtterance:
    try:
        ModelHolder.get_model(model, mx.float16)
    except Exception as error:
        raise TranscriptionError(f"Cannot load the Whisper checkpoint {model}: {error}") from error
    decode = WhisperDecoder(model)
    return lambda utterance_id: Utterance(utterance_id, decode)


class WhisperDecoder:
    def __init__(self, model: str) -> None:
        self._model = model

    def __call__(self, samples: np.ndarray) -> list[Word]:
        try:
            result = mlx_whisper.transcribe(
                samples,
                path_or_hf_repo=self._model,
                word_timestamps=True,
                condition_on_previous_text=False,
                fp16=True,
            )
        except Exception as error:
            raise TranscriptionError(f"Whisper inference failed: {error}") from error
        words = [word for segment in result["segments"] for word in segment["words"]]
        return [
            Word(word["word"].strip(), word["start"], word["end"])
            for word in words
            if word["word"].strip()
        ]
