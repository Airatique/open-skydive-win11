import time

import pytest

from open_skydive.session_record import SessionRecord, TaskRecord


@pytest.fixture
def task_record(tmp_path):
    return TaskRecord(SessionRecord(tmp_path / "session", {}, time.time), "task-1")
