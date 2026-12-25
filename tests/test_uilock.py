"""One program at a time on Bambu Studio."""

import os
import subprocess
import sys
import threading
import time

import pytest

from bambu_mcp import uilock

HOLD = "import sys,time\nfrom bambu_mcp import uilock\nwith uilock.studio('send print'):\n print('in', flush=True)\n time.sleep(float(sys.argv[1]))\n"


def holder(seconds):
    p = subprocess.Popen([sys.executable, "-c", HOLD, str(seconds)], stdout=subprocess.PIPE, text=True, env=dict(os.environ))
    assert p.stdout.readline().strip() == "in"
    return p


def test_waits_then_gives_up_with_a_reason():
    p = holder(30)
    try:
        with pytest.raises(uilock.StudioBusy, match="send print"):
            with uilock.studio("get status", wait_s=0.6):
                pass
    finally:
        p.kill()
        p.wait()
    with uilock.studio("get status", wait_s=5):  # the killed program's lock is gone
        pass


def test_gets_its_turn():
    p = holder(1.5)
    t = time.time()
    with uilock.studio("get status", wait_s=20):
        assert time.time() - t > 0.5
    p.wait()


def test_nested_and_between_threads():
    order = []
    with uilock.studio("a"):
        with uilock.studio("b"):
            pass

        def other():
            with uilock.studio("c", 10):
                order.append("c")

        t = threading.Thread(target=other)
        t.start()
        time.sleep(0.3)
        order.append("a")
    t.join(5)
    assert order == ["a", "c"]
