import subprocess
import sys

import pytest

from open_skydive.single_instance import AlreadyRunning, hold_single_instance


def test_a_second_instance_is_refused_while_the_first_holds_the_lock(tmp_path):
    path = tmp_path / "instance.lock"
    first = hold_single_instance(path)

    with pytest.raises(AlreadyRunning, match="already running"):
        hold_single_instance(path)

    first.close()
    hold_single_instance(path).close()


def test_the_lock_frees_when_the_holding_process_exits(tmp_path):
    path = tmp_path / "instance.lock"
    code = (
        "import sys; from pathlib import Path; "
        "from open_skydive.single_instance import hold_single_instance; "
        "hold_single_instance(Path(sys.argv[1]))"
    )
    subprocess.run([sys.executable, "-c", code, str(path)], check=True)

    hold_single_instance(path).close()
