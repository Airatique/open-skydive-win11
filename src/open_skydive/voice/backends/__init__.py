from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from open_skydive.voice.transcription import StartUtterance

type SpeechBackend = Literal["parakeet", "gigaam", "whisper"]


@dataclass(frozen=True)
class Backend:
    module: str
    extra: str | None


BACKENDS: dict[SpeechBackend, Backend] = {
    "parakeet": Backend("open_skydive.voice.backends.parakeet", None),
    "gigaam": Backend("open_skydive.voice.backends.gigaam", "gigaam"),
    "whisper": Backend("open_skydive.voice.backends.whisper", "whisper"),
}


class BackendUnavailable(Exception):
    pass


def load_backend(name: SpeechBackend, model: str) -> "StartUtterance":
    backend = BACKENDS[name]
    try:
        module = import_module(backend.module)
    except ModuleNotFoundError as error:
        if backend.extra is None:
            raise
        raise BackendUnavailable(
            f"The {name} speech backend needs {error.name}. Run: uv sync --extra {backend.extra}"
        ) from error
    return module.load(model)
