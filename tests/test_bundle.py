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

AD_HOC = "-"


def test_info_plist_keys(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path, AD_HOC)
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

    bundle = build_bundle(tmp_path / "apps", AD_HOC)
    icon = bundle / "Contents" / "Resources" / "OpenSkydive.icns"
    assert icon.read_bytes()[:4] == b"icns"


def test_bundle_is_signed(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path, AD_HOC)
    subprocess.run(["codesign", "-v", str(bundle)], check=True, capture_output=True)


def test_rebuild_replaces_the_bundle(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path, AD_HOC)
    stale = bundle / "Contents" / "stale.txt"
    stale.write_text("old")
    assert build_bundle(tmp_path, AD_HOC) == bundle
    assert not stale.exists()


def test_command_signs_with_the_local_identity_and_registers_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr(bundle_module, "require_identity", lambda: calls.append(("require",)))
    monkeypatch.setattr(
        bundle_module, "sign", lambda bundle, identity: calls.append(("sign", identity))
    )
    monkeypatch.setattr(
        bundle_module, "register_bundle", lambda bundle: calls.append(("register", bundle))
    )

    result = CliRunner().invoke(main, ["--target-dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert calls == [
        ("require",),
        ("sign", "OpenSkydive Local Signing"),
        ("register", tmp_path / "OpenSkydive.app"),
    ]
    assert result.output.splitlines() == [str(tmp_path / "OpenSkydive.app")]


def test_command_stops_before_building_when_the_identity_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("open_skydive.signing.has_identity", lambda: False)

    result = CliRunner().invoke(main, ["--target-dir", str(tmp_path)])

    assert result.exit_code == 1
    assert "uv run python -m open_skydive.signing" in result.output
    assert not (tmp_path / "OpenSkydive.app").exists()
