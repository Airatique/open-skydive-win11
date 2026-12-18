# Modified for Windows 11 byte-range locking.
import errno
import sys
import tempfile
from pathlib import Path
from typing import IO

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

LOCK_NAME = "OpenSkydive.lock"


class AlreadyRunning(RuntimeError):
    pass


def default_lock_path() -> Path:
    return Path(tempfile.gettempdir()) / LOCK_NAME


def hold_single_instance(path: Path) -> IO[str]:
    file = path.open("a", encoding="utf-8")
    try:
        if sys.platform == "win32":
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        file.close()
        if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLOCK):
            raise
        raise AlreadyRunning("OpenSkydive is already running.") from error
    return file
