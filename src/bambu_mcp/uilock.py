"""One program at a time on Bambu Studio's window.

An AI app, the website and the setup pages each run their own server, and all of them click in the
same Studio window. Windows releases the lock by itself if the program holding it ends.
"""

from __future__ import annotations

import json
import msvcrt
import os
import threading
import time
from contextlib import contextmanager

from . import config

LOCK_FILE = config.DATA_DIR / "studio.lock"
WHO_FILE = config.DATA_DIR / "studio.lock.json"
WAIT_S = 90

_local = threading.RLock()  # threads of this program
_depth = 0
_handle = None


class StudioBusy(RuntimeError):
    pass


def _who() -> str:
    try:
        d = json.loads(WHO_FILE.read_text(encoding="utf-8"))
        return f"{d['what']}, for {int(time.time() - d['since'])} s"
    except (OSError, ValueError, KeyError):
        return "another program"


@contextmanager
def studio(what: str, wait_s: float = WAIT_S):
    """Hold the Studio window while doing `what`. Can be nested. Raises StudioBusy after `wait_s`."""
    global _depth, _handle
    deadline = time.time() + wait_s
    if not _local.acquire(timeout=max(wait_s, 0)):
        raise StudioBusy(f"Bambu Studio is busy ({_who()}). Try again in a moment.")
    try:
        if _depth == 0:
            _handle = _lock(deadline)
            WHO_FILE.write_text(json.dumps({"what": what, "since": time.time(), "pid": os.getpid()}), encoding="utf-8")
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
            if _depth == 0:
                _handle.seek(0)
                msvcrt.locking(_handle.fileno(), msvcrt.LK_UNLCK, 1)
                _handle.close()
                _handle = None
    finally:
        _local.release()


def _lock(deadline: float):
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    f = LOCK_FILE.open("a+b")
    while True:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return f
        except OSError:
            if time.time() >= deadline:
                f.close()
                raise StudioBusy(f"Bambu Studio is busy with another program ({_who()}). Try again in a moment.") from None
            time.sleep(0.25)
