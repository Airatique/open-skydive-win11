"""Windows launcher. Preview speech independently of the desktop and planner."""

import ipaddress
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Load Pydantic before PySide installs its dynamic feature-import hooks.
from open_skydive.settings import VOSK_MODEL, Settings, Timings
from pydantic import ValidationError
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from open_skydive.voice.backends import BackendUnavailable, load_backend
from open_skydive.voice.microphone import Microphone
from open_skydive.voice.transcription import SpeechUpdate, Transcriber, TranscriptionError

SHORTCUTS = {"F8": "f8", "Правый Alt": "alt_r", "F9": "f9", "Правый Ctrl": "ctrl_r"}
PREVIEW_TIMINGS = Timings(300, 90, 700, 50)
STYLE = """
QDialog {background: #f3f6fa;}
QLabel, QComboBox, QLineEdit, QPushButton {font: 10pt "Segoe UI"; color: #142941;}
QLabel#brand {font: 600 17pt "Segoe UI";}
QLabel#heading {font: 600 12pt "Segoe UI";}
QLabel#note {color: #48617a;}
QLabel#warning {color: #a23325;}
QFrame#card {background: white; border: 1px solid #dce4ef; border-radius: 12px;}
QLineEdit, QComboBox {background: white; border: 1px solid #bdcbdd;
                      border-radius: 6px; padding: 6px 9px;}
QLineEdit:focus, QComboBox:focus {border: 1px solid #1460c9;}
QComboBox::drop-down {width: 28px; border: 0px;}
QPushButton {font-weight: 600; padding: 8px 18px; border-radius: 7px;
             color: #164996; background: #e6f0ff; border: 1px solid #bbd2f5;}
QPushButton:hover {background: #d6e5fc;}
QPushButton#primary {background: #1056b6; color: white; border-color: #1056b6;}
QPushButton#primary:hover {background: #094a9f;}
QPushButton:disabled {background: #dde4ee; color: #536b85; border-color: #d6dfeb;}
"""


class GuiSettings(Settings):
    """Use only the fields shown to the user. Never inherit provider credentials."""

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, **kwargs):
        return (init_settings,)


def model_path() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    return base / VOSK_MODEL


def local_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_settings(url: str, model: str, key: str, shortcut: str) -> GuiSettings:
    url, model, key = url.strip().rstrip("/"), model.strip(), key.strip()
    try:
        address = urlsplit(url)
        host = address.hostname
        _ = address.port
    except ValueError:
        raise ValueError("Проверьте адрес и порт сервера.") from None
    if not host or address.scheme not in ("https", "http"):
        raise ValueError("Укажите базовый адрес API, включая https:// или http://.")
    if any((address.username is not None, address.query, address.fragment, "\\" in url)):
        raise ValueError("Удалите из адреса параметры и данные авторизации.")
    if address.path.endswith("/responses"):
        raise ValueError("Уберите /responses из адреса. Приложение добавит этот путь само.")
    if address.scheme == "http" and not local_host(host):
        raise ValueError("Для удалённого API требуется HTTPS. HTTP доступен на этом ПК.")
    if not model:
        raise ValueError("Укажите имя модели с поддержкой изображений.")
    if not key and not local_host(host):
        raise ValueError("Укажите ключ удалённого API.")
    if key and (not key.isascii() or not key.isprintable()):
        raise ValueError("Проверьте символы в ключе API.")
    return GuiSettings(
        _env_file=None,
        openai_base_url=url,
        openai_model=model,
        openai_api_key=key or "local",
        speech_backend="vosk",
        speech_model=str(model_path()),
        listen_shortcut=shortcut,
        record_sessions=False,
    )


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        canvas = QPixmap(size, size)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 64, size / 64)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1256b9"))
        painter.drawRoundedRect(0, 0, 64, 64, 16, 16)
        for i, height in enumerate((10, 24, 40, 20, 10)):
            pen = QPen(QColor("#86eff4" if i == 2 else "white"), 5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(12 + i * 10, 32 - height // 2, 12 + i * 10, 32 + height // 2)
        painter.end()
        icon.addPixmap(canvas)
    return icon


def label(text: str, kind: str = "note") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setObjectName(kind)
    return widget


def card(parent: QVBoxLayout) -> QVBoxLayout:
    frame = QFrame()
    frame.setObjectName("card")
    child = QVBoxLayout(frame)
    child.setContentsMargins(18, 14, 18, 16)
    child.setSpacing(10)
    parent.addWidget(frame)
    return child


class Setup(QDialog):
    def __init__(self, preferences: QSettings):
        super().__init__()
        self.settings: GuiSettings | None = None
        self.preferences = preferences
        self.preview: Transcriber | None = None
        self.mic = Microphone(PREVIEW_TIMINGS, self)
        self.mic.error.connect(self.end_preview)
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.timeout.connect(lambda: self.end_preview("Не услышал фразу. Попробуйте ещё раз."))
        self.setWindowTitle("OpenSkydive для Windows 11")
        self.setWindowIcon(app_icon())
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(544)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 20)
        layout.setSpacing(12)
        top = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(42, 42))
        top.addWidget(logo)
        top.addSpacing(6)
        brand = label("OpenSkydive", "brand")
        brand.setWordWrap(False)
        top.addWidget(brand)
        top.addStretch()
        top.addWidget(label("Windows 11   /   x64"))
        layout.addLayout(top)

        voice = card(layout)
        row = QHBoxLayout()
        row.addWidget(label("Русская речь", "heading"))
        row.addStretch()
        self.test = QPushButton("Проверить микрофон")
        self.test.setAutoDefault(False)
        self.test.clicked.connect(self.toggle_preview)
        row.addWidget(self.test)
        voice.addLayout(row)
        self.result = label("Vosk работает на этом ПК. При проверке команды не выполняются.")
        voice.addWidget(self.result)

        agent = card(layout)
        agent.addWidget(label("Управление компьютером", "heading"))
        agent.addWidget(label("Нужна модель с поддержкой изображений и Responses API."))
        form = QFormLayout()
        form.setSpacing(10)
        self.url = QLineEdit(preferences.value("url", "", type=str))
        self.url.setPlaceholderText("Например, http://127.0.0.1:1234/v1")
        self.model = QLineEdit(preferences.value("model", "", type=str))
        self.model.setPlaceholderText("Идентификатор модели на сервере")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Не сохраняется. Локально можно без ключа")
        self.shortcut = QComboBox()
        self.shortcut.addItems(list(SHORTCUTS))
        self.shortcut.setCurrentText(preferences.value("shortcut", "F8", type=str))
        form.addRow("Адрес API", self.url)
        form.addRow("Модель", self.model)
        form.addRow("Ключ API", self.key)
        form.addRow("Микрофон", self.shortcut)
        agent.addLayout(form)
        agent.addWidget(label(
            "Агент отправляет текст и снимки основного экрана указанной модели "
            "и может нажимать клавиши и кнопки. Запросы могут быть платными. "
            "Аудио остаётся на ПК."
        ))
        self.problem = label("", "warning")
        self.problem.hide()
        agent.addWidget(self.problem)
        foot = QHBoxLayout()
        stop = label("Остановить задачу — Esc дважды")
        stop.setWordWrap(False)
        foot.addWidget(stop)
        foot.addStretch()
        self.start = QPushButton("Включить агента")
        self.start.setObjectName("primary")
        self.start.setAutoDefault(False)
        self.start.clicked.connect(self.configure)
        foot.addWidget(self.start)
        layout.addLayout(foot)
        self.finished.connect(lambda: self.end_preview(""))

    def toggle_preview(self) -> None:
        if self.preview is not None:
            self.end_preview("Проверка остановлена.")
            return
        try:
            self.preview = Transcriber(lambda: load_backend("vosk", str(model_path())))
        except (BackendUnavailable, TranscriptionError) as error:
            self.end_preview(str(error))
            return
        self.start.setEnabled(False)
        self.test.setText("Остановить")
        self.result.setText("Скажите короткую фразу и сделайте паузу…")
        self.preview.updated.connect(self.preview_text)
        self.preview.failed.connect(lambda error: self.end_preview(error.text))
        self.mic.snapshot.connect(self.preview.listen)
        self.mic.finished.connect(self.preview.finish)
        self.timeout.start(15_000)
        self.mic.start()

    def preview_text(self, update: SpeechUpdate) -> None:
        if self.preview is None:
            return
        if update.final:
            self.end_preview(update.text or "Не удалось разобрать фразу.")
        elif update.text:
            self.result.setText(update.text)

    def end_preview(self, text: str) -> None:
        self.timeout.stop()
        self.mic.stop()
        transcriber, self.preview = self.preview, None
        if transcriber is not None:
            self.mic.snapshot.disconnect(transcriber.listen)
            self.mic.finished.disconnect(transcriber.finish)
            transcriber.close()
            transcriber.deleteLater()
        self.start.setEnabled(True)
        self.test.setText("Проверить микрофон")
        self.result.setText(text)

    def configure(self) -> None:
        try:
            self.settings = make_settings(
                self.url.text(), self.model.text(), self.key.text(),
                SHORTCUTS[self.shortcut.currentText()],
            )
        except ValidationError:
            self.problem.setText("Проверьте адрес API и имя модели.")
            self.problem.show()
            return
        except ValueError as error:
            self.problem.setText(str(error))
            self.problem.show()
            return
        self.key.clear()
        self.preferences.setValue("url", self.settings.openai_base_url)
        self.preferences.setValue("model", self.settings.openai_model)
        self.preferences.setValue("shortcut", self.shortcut.currentText())
        self.accept()
