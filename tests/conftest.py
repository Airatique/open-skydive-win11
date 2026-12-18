# Modified for the platform-specific Windows 11 test suite.
import sys
import time

import pytest

from open_skydive.session_record import SessionRecord, TaskRecord

if sys.platform == "win32":
    collect_ignore = ["adapters/test_mac.py", "test_bundle.py", "test_signing.py"]


@pytest.fixture
def task_record(tmp_path):
    return TaskRecord(SessionRecord(tmp_path / "session", {}, time.time), "task-1")


@pytest.fixture
def pointer_input():
    from vla_client.screen import MouseCommand, ScreenPoint

    def enable(thin):
        play = thin.play_pointer
        thin.commands = [MouseCommand(ScreenPoint(120, 80), True, False, 0)]

        def run(*args):
            end = play(*args)
            for command in thin.commands:
                thin.desktop.apply(command)
            return end

        thin.play_pointer = run

    return enable
