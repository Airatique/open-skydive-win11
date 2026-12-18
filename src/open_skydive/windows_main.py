"""Windows entry point with an offline diagnostic mode for the packaged app."""

import json
import logging
import os
import sys
import tempfile
import traceback
from pathlib import Path

from open_skydive.windows_setup import Setup, app_icon, make_settings, model_path
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from open_skydive.app import APP_NAME, Caption, Panel, Tray, load_backend, load_prompt, name_process, run_app
from open_skydive.single_instance import AlreadyRunning, default_lock_path, hold_single_instance


def self_test() -> dict:
    """No user settings, real input, mic, hardware capture, hooks, or network."""
    with tempfile.TemporaryDirectory() as tmp:
        setup = Setup(QSettings(str(Path(tmp) / "test.ini"), QSettings.Format.IniFormat))
        setup.ensurePolished()
        setup.adjustSize()
        setup.close()
    settings = make_settings("http://127.0.0.1:1234/v1", "offline", "", "f8")
    if settings.record_sessions or settings.dexter_server_url or "Windows" not in load_prompt():
        raise RuntimeError("Unexpected planner configuration")
    panel, caption, tray = Panel(), Caption(), Tray(windows=True)
    try:
        phrase = "Кириллица: Ёжик, нефть, пласт, скважина"
        panel.set_task(phrase)
        if panel.input_window.property("task") != phrase:
            raise RuntimeError("Unicode round-trip failed")
        start = load_backend("vosk", str(model_path()))
        result = start(1).advance(bytes(32000), final=True)
        if result.text or not result.final:
            raise RuntimeError("Unexpected speech result for silence")
    finally:
        panel.close()
        caption.close()
        tray.close()
    return dict(ok=True, windows_prompt=True, qml=True, unicode=True, vosk_silence=True)


def main() -> int:
    check = sys.argv[1:] == ["--self-test"]
    if check:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["QT_QUICK_BACKEND"] = "software"
    name_process(APP_NAME)
    qt = QApplication([sys.argv[0]])
    qt.setQuitOnLastWindowClosed(False)
    qt.setWindowIcon(app_icon())
    if check:
        try:
            report = self_test()
        except Exception:
            report = {"ok": False, "error": traceback.format_exc()}
        Path("OpenSkydive-check.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 0 if report["ok"] else 1

    logging.basicConfig(handlers=[logging.NullHandler()], level=logging.WARNING)
    try:
        with hold_single_instance(default_lock_path()):
            setup = Setup(QSettings("OpenSkydiveWin11", "Launcher"))
            if not setup.exec() or setup.settings is None:
                return 0
            settings = setup.settings
            setup.deleteLater()
            return run_app(settings, qt)
    except AlreadyRunning:
        QMessageBox.information(None, APP_NAME, "Программа уже запущена. Проверьте системный трей.")
    except Exception as error:
        QMessageBox.critical(None, APP_NAME, f"Не удалось запустить агента.\n{error}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
