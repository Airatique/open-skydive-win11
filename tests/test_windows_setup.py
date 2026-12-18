"""Test the Windows launcher without activating hooks, mic, API or screen capture."""

import sys
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings

from open_skydive.session_record import EventKind, Sequences, SoundFormat

if sys.platform == "win32":
    from open_skydive.windows_setup import Setup, make_settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")


def test_gui_never_inherits_a_provider_or_disk_recording(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("DEXTER_SERVER_URL=ws://example.invalid/ws", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "outside")
    monkeypatch.setenv("RECORD_SESSIONS", "true")
    monkeypatch.setenv("OPENAI_MODEL_PARAMS", "not-json")
    settings = make_settings("http://[::1]:8000/v1/", "demo", "", "f8")
    assert settings.openai_base_url == "http://[::1]:8000/v1"
    assert settings.openai_api_key.get_secret_value() == "local"
    assert not settings.record_sessions
    assert settings.dexter_server_url is None
    assert settings.openai_model_params == {}


@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///local",
        "http://127.0.0.1.example.org/v1",
        "https://info@demo.example.org/v1",
        "https://demo.example.org/v1?key=test",
        "https://demo.example.org/v1/responses",
        "http://localhost:65537/v1",
    ],
)
def test_bad_endpoint_never_opens_agent(endpoint):
    with pytest.raises(ValueError):
        make_settings(endpoint, "demo", "test", "f8")


def test_settings_hide_key_and_block_missing_model(qtbot, tmp_path):
    path = tmp_path / "preferences.ini"
    prefs = QSettings(str(path), QSettings.Format.IniFormat)
    widget = Setup(prefs)
    qtbot.addWidget(widget)
    widget.url.setText("https://example.org/v1")
    widget.key.setText("test-session-only")
    widget.configure()
    assert widget.settings is None
    assert widget.problem.text()
    widget.model.setText("demo")
    widget.configure()
    prefs.sync()
    assert widget.settings.listen_shortcut == "f8"
    assert widget.settings.openai_api_key.get_secret_value() == "test-session-only"
    assert not widget.key.text()
    assert b"test-session-only" not in path.read_bytes()
    assert set(prefs.allKeys()) == {"url", "model", "shortcut"}


def test_mic_preview_has_no_agent_and_stops_on_error(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("open_skydive.windows_setup.load_backend", lambda *args: Mock())
    widget = Setup(QSettings(str(tmp_path / "setup.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget.mic, "start", Mock())
    widget.toggle_preview()
    assert not widget.start.isEnabled()
    widget.mic.error.emit("Микрофон недоступен")
    assert widget.result.text() == "Микрофон недоступен"
    assert widget.settings is None
    assert widget.preview is None
    assert not widget.timeout.isActive()
    assert widget.start.isEnabled()


def test_tray_uses_windows_actions(qtbot):
    from open_skydive.panel.tray import Tray

    tray = Tray(windows=True)
    try:
        labels = [a.text() for a in tray.menu.actions()]
        assert "Микрофон" in labels
        assert "Текущие настройки" in labels
        assert "Выход" in labels
    finally:
        tray.close()


def test_private_session_discards_everything(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sessions = Sequences(None, 60, {})
    session = sessions.touch(busy=False)
    session.event(EventKind.USER_MESSAGE, text="Кириллица: Ёжик, нефть, пласт, скважина")
    assert session.image(b"jpeg") == ""
    assert session.audio(1, bytes(16000), SoundFormat(16000, 2)) == ""
    sessions.close()
    assert not list(tmp_path.iterdir())
