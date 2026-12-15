import plistlib
import stat
import subprocess
from importlib.metadata import version
from pathlib import Path

import pytest
from click.testing import CliRunner
from PySide6.QtGui import QImage

from open_skydive import bundle as bundle_module
from open_skydive.bundle import (
    ICONSET_BASE_SIZES,
    build_bundle,
    find_checkout_root,
    main,
    write_iconset,
    write_launcher,
)


def test_info_plist_keys(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path)
    with (bundle / "Contents" / "Info.plist").open("rb") as file:
        info = plistlib.load(file)
    assert info["CFBundleName"] == "OpenSkydive"
    assert info["CFBundleDisplayName"] == "OpenSkydive"
    assert info["CFBundleIdentifier"] == "com.steelmanlabs.openskydive"
    assert info["CFBundleExecutable"] == "OpenSkydive"
    assert info["CFBundleIconFile"] == "OpenSkydive"
    assert info["CFBundlePackageType"] == "APPL"
    assert info["CFBundleVersion"] == version("open-skydive")
    assert info["CFBundleShortVersionString"] == version("open-skydive")
    assert info["NSMicrophoneUsageDescription"]
    assert info["LSMultipleInstancesProhibited"] is True
    assert info["NSHighResolutionCapable"] is True


def test_launcher_runs_the_script_in_its_own_process_with_the_venv(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "Library" / "Logs").mkdir(parents=True)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    venv_bin = find_checkout_root() / ".venv" / "bin"
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import os, sys\n"
        "import open_skydive\n"
        "print('cwd', os.getcwd())\n"
        "print('prefix', sys.prefix)\n"
        "print('argv', sys.argv)\n"
        "sys.exit(3)\n"
    )
    launcher = tmp_path / "OpenSkydive"
    write_launcher(launcher, checkout, venv_bin / "python3", probe)
    assert launcher.stat().st_mode & stat.S_IXUSR

    done = subprocess.run(
        [str(launcher)], env={"HOME": str(home)}, capture_output=True, check=False
    )

    log = (home / "Library" / "Logs" / "OpenSkydive.log").read_text()
    assert done.returncode == 3, log
    assert f"cwd {checkout.resolve()}" in log
    assert f"prefix {venv_bin.parent}" in log
    assert f"argv ['{probe}']" in log


def test_icon_is_built_from_every_iconset_size(tmp_path: Path) -> None:
    iconset = tmp_path / "OpenSkydive.iconset"
    iconset.mkdir()
    write_iconset(iconset)
    expected = {f"icon_{base}x{base}.png" for base in ICONSET_BASE_SIZES}
    expected |= {f"icon_{base}x{base}@2x.png" for base in ICONSET_BASE_SIZES}
    assert {path.name for path in iconset.iterdir()} == expected
    image = QImage(str(iconset / "icon_512x512@2x.png"))
    assert image.width() == 1024
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(512, 512).name() == "#0a84ff"

    bundle = build_bundle(tmp_path / "apps")
    icon = bundle / "Contents" / "Resources" / "OpenSkydive.icns"
    assert icon.read_bytes()[:4] == b"icns"


def test_bundle_is_signed(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path)
    subprocess.run(["codesign", "-v", str(bundle)], check=True, capture_output=True)


def test_rebuild_replaces_the_bundle(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path)
    stale = bundle / "Contents" / "stale.txt"
    stale.write_text("old")
    assert build_bundle(tmp_path) == bundle
    assert not stale.exists()


def test_command_registers_the_bundle_and_resets_its_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr(
        bundle_module, "register_bundle", lambda bundle: calls.append(("register", bundle))
    )
    monkeypatch.setattr(bundle_module, "reset_permissions", lambda: calls.append(("reset",)))

    result = CliRunner().invoke(main, ["--target-dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert calls == [("register", tmp_path / "OpenSkydive.app"), ("reset",)]
    lines = result.output.splitlines()
    assert lines[0] == str(tmp_path / "OpenSkydive.app")
    assert lines[1] == bundle_module.PERMISSIONS_NOTICE


def test_reset_permissions_resets_every_service_for_the_bundle_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands = []
    monkeypatch.setattr(bundle_module, "run_tool", commands.append)

    bundle_module.reset_permissions()

    assert commands == [
        ["tccutil", "reset", service, "com.steelmanlabs.openskydive"]
        for service in ("ScreenCapture", "Accessibility", "ListenEvent", "Microphone")
    ]


def test_a_failed_reset_stops_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(command):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(bundle_module, "run_tool", refuse)

    with pytest.raises(subprocess.CalledProcessError):
        bundle_module.reset_permissions()
