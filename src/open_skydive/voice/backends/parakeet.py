import mlx.core as mx
import numpy as np
from parakeet_mlx import from_pretrained
from parakeet_mlx.alignment import AlignedToken
from parakeet_mlx.audio import get_logmel

from open_skydive.voice.transcription import (
    StartUtterance,
    TranscriptionError,
    Utterance,
    Word,
)

WORD_START = " "


def load(model: str) -> StartUtterance:
    decode = ParakeetDecoder(model)
    return lambda utterance_id: Utterance(utterance_id, decode)


class ParakeetDecoder:
    def __init__(self, model_id: str) -> None:
        self._model = from_pretrained(model_id)

    def __call__(self, samples: np.ndarray) -> list[Word]:
        try:
            mel = get_logmel(mx.array(samples), self._model.preprocessor_config)
            result = self._model.generate(mel)[0]
        except Exception as error:
            raise TranscriptionError(f"Parakeet inference failed: {error}") from error
        return words_of([token for sentence in result.sentences for token in sentence.tokens])


def words_of(tokens: list[AlignedToken]) -> list[Word]:
    words: list[Word] = []
    for token in tokens:
        if words and not token.text.startswith(WORD_START):
            last = words[-1]
            words[-1] = Word(last.text + token.text, last.start_s, token.end)
        else:
            words.append(Word(token.text.strip(), token.start, token.end))
    return [word for word in words if word.text.strip()]
