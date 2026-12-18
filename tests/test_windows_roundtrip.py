"""Windows panel to Responses SSE to Dexter, without a network or desktop connection."""

import sys
from unittest.mock import Mock

import httpx
import pytest
from vla_protocol import Platform

from tests import test_app

if sys.platform == "win32":
    from dexter_adapter_windows.keyboard import Keyboard
    from dexter_adapter_windows.win32 import KEYEVENTF_UNICODE

# These fixtures supply the Qt panel, MockTransport endpoint and synthetic Dexter screen.
build_stack = test_app.build_stack
dexter = test_app.dexter


@pytest.mark.skipif(sys.platform != "win32", reason="Windows input encoding")
def test_typed_russian_instruction_reaches_windows_and_finishes(
    build_stack, dexter, qtbot, monkeypatch
):
    async def forbid_network(self, request):
        pytest.fail("The round trip must use MockTransport")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbid_network)
    dexter.adapter.name = Platform.WINDOWS
    inputs = []
    keyboard = Keyboard(controller=Mock(), send=inputs.extend)
    dexter.screen.type_text = keyboard.type_text
    phrase = "Кириллица: Ёжик, нефть, пласт, скважина"
    instruction = f"Введи в открытое поле текст «{phrase}»"
    goal = {"id": "goal", "item": "Ввести текст", "instruction_ids": ["1"], "done": False}
    action = {"id": "entry", "plan_item_id": "goal", "tool": "type", "text": phrase}
    result = "Текст введён."
    replies = [
        {"kind": "submit", "plan": [goal], "actions": [action]},
        {"kind": "finish", "plan": [dict(goal, done=True)], "text": result},
    ]
    stack = build_stack(replies, test_app.real_desktop(dexter))

    stack.type_text(instruction)
    qtbot.waitUntil(lambda: result in stack.notices(), timeout=15000)
    qtbot.waitUntil(lambda: not stack.panel.input_window.property("running"), timeout=5000)

    first, verification = stack.endpoint.requests
    assert first["stream"] is True
    assert "Windows 11" in first["input"][0]["content"]
    assert instruction in stack.endpoint.user_texts(0)[0]
    assert verification["input"][-1]["content"][-1]["type"] == "input_image"
    assert f"entry type {phrase!r}: done" in stack.endpoint.user_texts(1)[-1]
    down = [event.union.ki for event in inputs if event.union.ki.dwFlags == KEYEVENTF_UNICODE]
    assert "".join(chr(event.wScan) for event in down) == phrase
    assert "release_all" in dexter.adapter.order
