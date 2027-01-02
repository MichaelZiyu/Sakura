"""Non-blocking cross-process lock shared by the service and its CLI."""

from contextlib import contextmanager
import errno
import os

import db


def _try_lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno != errno.EACCES:
                raise
            raise BlockingIOError("export lock held") from error
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def exclusive_export():
    path = os.environ.get("SAKURA_EXPORT_LOCK", str(db.DB_PATH.with_suffix(".export.lock")))
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            _try_lock(fd)
        except BlockingIOError as error:
            raise RuntimeError("EXPORT_BUSY") from error
        yield
    finally:
        os.close(fd)
