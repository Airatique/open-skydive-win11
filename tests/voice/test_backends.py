# Modified for the Windows 11 fork to cover both platforms' default speech backends.
from types import SimpleNamespace
from typing import get_args

import pytest

from open_skydive.voice import backends
from open_skydive.voice.backends import (
    BACKENDS,
    BackendUnavailable,
    SpeechBackend,
    load_backend,
)


def test_every_preset_name_has_a_backend():
    assert set(get_args(SpeechBackend.__value__)) == set(BACKENDS)


def test_loading_imports_only_the_chosen_module_and_passes_the_model(monkeypatch):
    imported = []
    loaded = []
    module = SimpleNamespace(load=lambda model: loaded.append(model) or "start")

    def fake_import(name):
        imported.append(name)
        return module

    monkeypatch.setattr(backends, "import_module", fake_import)

    assert load_backend("whisper", "mlx-community/whisper-tiny") == "start"
    assert imported == [BACKENDS["whisper"].module]
    assert loaded == ["mlx-community/whisper-tiny"]


@pytest.mark.parametrize("name", ["gigaam", "whisper"])
def test_a_missing_optional_library_names_the_install_command(monkeypatch, name):
    def missing(module):
        raise ModuleNotFoundError("No module named 'torch'", name="torch")

    monkeypatch.setattr(backends, "import_module", missing)

    with pytest.raises(BackendUnavailable, match=f"needs torch. Run: uv sync --extra {name}"):
        load_backend(name, "model")


def test_a_missing_library_of_the_base_backend_stays_a_plain_import_error(monkeypatch):
    def missing(module):
        raise ModuleNotFoundError("No module named 'parakeet_mlx'", name="parakeet_mlx")

    monkeypatch.setattr(backends, "import_module", missing)

    with pytest.raises(ModuleNotFoundError, match="parakeet_mlx"):
        load_backend("parakeet", "model")


def test_platform_default_backends_install_without_an_extra():
    assert {name for name, backend in BACKENDS.items() if backend.extra is None} == {
        "parakeet",
        "vosk",
    }
