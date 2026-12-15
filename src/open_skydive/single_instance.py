import fcntl
import tempfile
from pathlib import Path
from typing import IO

LOCK_NAME = "OpenSkydive.lock"


class AlreadyRunning(RuntimeError):
    pass


def default_lock_path() -> Path:
    return Path(tempfile.gettempdir()) / LOCK_NAME


def hold_single_instance(path: Path) -> IO[str]:
    file = path.open("a")
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        file.close()
        raise AlreadyRunning("OpenSkydive is already running.") from error
    return file
