import json
import plistlib
import shutil
import subprocess
import sysconfig
import tempfile
from importlib.metadata import version
from pathlib import Path

import click
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from open_skydive.adapters.mac import MICROPHONE_REASON

APP_NAME = "OpenSkydive"
BUNDLE_IDENTIFIER = "com.steelmanlabs.openskydive"
ORB_COLOR = "#0a84ff"
ICON_MARGIN = 0.1
ICONSET_BASE_SIZES = (16, 32, 128, 256, 512)
LOG_NAME = f"Library/Logs/{APP_NAME}.log"
LAUNCHER_SOURCE = """#include <Python.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static const char *CHECKOUT = {checkout};
static const char *PYTHON = {python};
static const char *SCRIPT = {script};
static const char *LOG_NAME = {log_name};

static int fail(PyConfig *config, PyStatus status) {{
    PyConfig_Clear(config);
    Py_ExitStatusException(status);
    return 1;
}}

int main(void) {{
    const char *home = getenv("HOME");
    if (home == NULL) {{
        fputs("HOME is not set\\n", stderr);
        return 1;
    }}
    char log_path[PATH_MAX];
    if (snprintf(log_path, sizeof log_path, "%s/%s", home, LOG_NAME) >= (int)sizeof log_path) {{
        fputs("the log path is too long\\n", stderr);
        return 1;
    }}
    if (freopen(log_path, "a", stdout) == NULL || freopen(log_path, "a", stderr) == NULL) {{
        perror(log_path);
        return 1;
    }}
    if (chdir(CHECKOUT) != 0) {{
        perror(CHECKOUT);
        return 1;
    }}
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.parse_argv = 0;
    char *argv[] = {{(char *)SCRIPT}};
    PyStatus status = PyConfig_SetBytesString(&config, &config.program_name, PYTHON);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesString(&config, &config.executable, PYTHON);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesString(&config, &config.run_filename, SCRIPT);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesArgv(&config, 1, argv);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) return fail(&config, status);
    PyConfig_Clear(&config);
    return Py_RunMain();
}}
"""
PERMISSION_SERVICES = ("ScreenCapture", "Accessibility", "ListenEvent", "Microphone")
LSREGISTER = Path(
    "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/"
    "LaunchServices.framework/Versions/A/Support/lsregister"
)
PERMISSIONS_NOTICE = (
    "Screen Recording, Accessibility, Input Monitoring and Microphone are reset for this build, "
    "because macOS ties them to the exact build. Quit OpenSkydive, open it again and allow each one."
)


@click.command()
@click.option(
    "--target-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("~/Applications"),
    show_default=True,
    help="Folder that receives OpenSkydive.app.",
)
def main(target_dir: Path) -> None:
    bundle = build_bundle(target_dir.expanduser())
    register_bundle(bundle)
    reset_permissions()
    click.echo(bundle)
    click.echo(PERMISSIONS_NOTICE)


def build_bundle(target_dir: Path) -> Path:
    executable = find_checkout_root() / ".venv" / "bin" / "open-skydive"
    if not executable.is_file():
        raise FileNotFoundError(f"{executable} is missing, run uv sync first")
    bundle = target_dir / f"{APP_NAME}.app"
    if bundle.exists():
        shutil.rmtree(bundle)
    contents = bundle / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    write_info_plist(contents / "Info.plist")
    write_launcher(
        contents / "MacOS" / APP_NAME,
        executable.parents[2],
        executable.parent / "python3",
        executable,
    )
    write_icon(contents / "Resources" / f"{APP_NAME}.icns")
    sign_bundle(bundle)
    return bundle


def find_checkout_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise FileNotFoundError("no pyproject.toml above open_skydive.bundle")


def write_info_plist(path: Path) -> None:
    package_version = version("open-skydive")
    info = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_IDENTIFIER,
        "CFBundleExecutable": APP_NAME,
        "CFBundleIconFile": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": package_version,
        "CFBundleShortVersionString": package_version,
        "NSMicrophoneUsageDescription": MICROPHONE_REASON,
        "NSHighResolutionCapable": True,
        "LSMultipleInstancesProhibited": True,
    }
    with path.open("wb") as file:
        plistlib.dump(info, file)


def write_launcher(path: Path, checkout: Path, python: Path, script: Path) -> None:
    source = LAUNCHER_SOURCE.format(
        checkout=json.dumps(str(checkout)),
        python=json.dumps(str(python)),
        script=json.dumps(str(script)),
        log_name=json.dumps(LOG_NAME),
    )
    library_dir = sysconfig.get_config_var("LIBDIR")
    with tempfile.TemporaryDirectory() as work:
        source_path = Path(work) / "launcher.c"
        source_path.write_text(source)
        run_tool(
            [
                "clang",
                "-O2",
                f"-I{sysconfig.get_paths()['include']}",
                f"-L{library_dir}",
                f"-lpython{sysconfig.get_config_var('LDVERSION')}",
                f"-Wl,-rpath,{library_dir}",
                str(source_path),
                "-o",
                str(path),
            ]
        )


def write_icon(path: Path) -> None:
    with tempfile.TemporaryDirectory() as work:
        iconset = Path(work) / f"{APP_NAME}.iconset"
        iconset.mkdir()
        write_iconset(iconset)
        run_tool(["iconutil", "-c", "icns", str(iconset), "-o", str(path)])


def write_iconset(iconset: Path) -> None:
    for base in ICONSET_BASE_SIZES:
        render_orb(base).save(str(iconset / f"icon_{base}x{base}.png"))
        render_orb(base * 2).save(str(iconset / f"icon_{base}x{base}@2x.png"))


def render_orb(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(ORB_COLOR))
    margin = size * ICON_MARGIN
    painter.drawEllipse(QRectF(margin, margin, size - 2 * margin, size - 2 * margin))
    painter.end()
    return image


def sign_bundle(bundle: Path) -> None:
    run_tool(["codesign", "--force", "--deep", "-s", "-", str(bundle)])


def register_bundle(bundle: Path) -> None:
    run_tool([str(LSREGISTER), "-f", str(bundle)])


def reset_permissions() -> None:
    for service in PERMISSION_SERVICES:
        run_tool(["tccutil", "reset", service, BUNDLE_IDENTIFIER])


def run_tool(command: list[str]) -> None:
    subprocess.run(command, check=True, capture_output=True, text=True)


if __name__ == "__main__":
    main()
