# Modified to check the native dependencies on Windows 11.
import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[1]
PRIVATE_PACKAGES = ["steel_agent", "steel_vla_client", "steel_vla_protocol", "agent_protocol"]


@pytest.mark.parametrize(
    ("module", "source"),
    [
        ("dexter_client", "dexter/src/client"),
        ("vla_client", "dexter/src/interfaces"),
        ("vla_protocol", "dexter/src/interfaces"),
        ("dexter_adapter_windows", "dexter/src/adapters/windows")
        if sys.platform == "win32"
        else ("dexter_adapter_mac", "dexter/src/adapters/mac"),
    ],
)
def test_dexter_packages_load_from_this_checkouts_submodule(module, source):
    loaded = importlib.import_module(module)
    assert Path(loaded.__file__).resolve().is_relative_to(CHECKOUT / source)


def test_the_native_adapter_and_client_entry_points_import():
    if sys.platform == "win32":
        from dexter_adapter_windows import WindowsAdapter as Adapter
    else:
        from dexter_adapter_mac import MacAdapter as Adapter
    from dexter_client import connect  # noqa: PLC0415

    assert callable(connect)
    assert callable(Adapter)


@pytest.mark.parametrize(
    "module",
    [
        "PySide6.QtQuick",
        "PySide6.QtMultimedia",
        *(["vosk", "windows_capture"] if sys.platform == "win32" else ["parakeet_mlx", "mlx.core"]),
        "webrtcvad",
        "numpy",
        "httpx",
    ],
)
def test_shared_app_dependencies_import(module):
    importlib.import_module(module)


@pytest.mark.parametrize("module", PRIVATE_PACKAGES)
def test_private_steelman_packages_are_not_installed(module):
    assert importlib.util.find_spec(module) is None


def test_the_base_app_loads_no_optional_speech_library():
    script = (
        "import sys\n"
        "import open_skydive.app\n"
        "from open_skydive.voice import backends\n"
        "print(sorted({'torch', 'gigaam', 'mlx_whisper'} & set(sys.modules)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"
