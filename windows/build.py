"""Create an unpack-and-run Windows 11 x64 directory (run in the project venv)."""

import hashlib
import importlib.metadata
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = "vosk-model-small-ru-0.22"
MODEL_SHA = "961d5ff98a17f4aa6de69864d0aa71fa5bac682301d2b5d17a3f24c5c99a46d4"
DIST = ROOT / "dist" / "OpenSkydive"
BUILD = ROOT / "build"


def model() -> None:
    path = ROOT / (MODEL + ".zip")
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != MODEL_SHA:
        raise SystemExit(f"Download https://alphacephei.com/vosk/models/{path.name} and check SHA-256.")
    with zipfile.ZipFile(path) as archive:
        archive.extractall(DIST / "models")


def notices() -> None:
    dest = DIST / "licenses"
    dest.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "LICENSE", DIST / "LICENSE")
    shutil.copyfile(ROOT / "dexter/LICENSE", dest / "Dexter-LICENSE")
    versions = []
    for package in importlib.metadata.distributions():
        versions.append(f"{package.name} {package.version}")
        for file in package.files or ():
            if "dist-info" not in str(file) or ".." in file.parts:
                continue
            if any(k in str(file).lower() for k in ("license", "copying", "notice")):
                target = dest.joinpath(*file.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(package.locate_file(file), target)
    (dest / "environment.txt").write_text("\n".join(sorted(versions)) + "\n", encoding="utf-8")
    for filename in ["LICENSE.txt", "LICENSE"]:
        path = Path(sys.base_prefix) / filename
        if path.is_file():
            shutil.copyfile(path, dest / "Python-LICENSE.txt")
            break


def build() -> None:
    if sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Build on Windows x64.")
    os.chdir(ROOT)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(BUILD / "cache")
    from open_skydive.windows_setup import app_icon
    from PIL import Image
    from PySide6.QtWidgets import QApplication

    BUILD.mkdir(exist_ok=True)
    app = QApplication([])
    if not app_icon().pixmap(256, 256).save(str(BUILD / "icon.png")):
        raise RuntimeError("Could not render icon")
    with Image.open(BUILD / "icon.png") as icon:
        icon.save(BUILD / "OpenSkydive.ico")
    app.quit()
    subprocess.run([
        sys.executable, "-X", "utf8", "-m", "PyInstaller", "--noconfirm", "--windowed",
        "--onedir", "--noupx", "--name", "OpenSkydive", "--log-level", "WARN",
        "--additional-hooks-dir", str(ROOT / "windows/hooks"),
        "--specpath", "build", "--icon", str(BUILD / "OpenSkydive.ico"),
        "--manifest", str(ROOT / "windows/app.manifest"),
        "--collect-data", "open_skydive", "--collect-all", "vosk",
        "--hidden-import", "_cffi_backend", "--hidden-import", "open_skydive.voice.backends.vosk_local",
        "--hidden-import", "pynput.keyboard._win32", "--hidden-import", "pynput.mouse._win32",
        "--exclude-module", "pytest", "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets", "--exclude-module", "tkinter",
        "src/open_skydive/windows_main.py",
    ], check=True)
    model()
    notices()
    shutil.copyfile(ROOT / "WINDOWS.md", DIST / "WINDOWS.md")
    subprocess.run([DIST / "OpenSkydive.exe", "--self-test"], cwd=BUILD, check=True, timeout=90)


if __name__ == "__main__":
    build()
