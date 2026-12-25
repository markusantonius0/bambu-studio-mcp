"""Setup and calibration: pages in the user's browser, served only on this PC."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .. import config, install, settings

RUN_FILE = config.DATA_DIR / "setup.json"  # address and key of the running setup server


def running() -> str | None:
    """The running setup server's address (with its key), or None."""
    try:
        d = json.loads(RUN_FILE.read_text(encoding="utf-8"))
        base = f"http://127.0.0.1:{int(d['port'])}"
        req = urllib.request.Request(f"{base}/api/ping", headers={"X-Setup-Key": d["key"]})
        with urllib.request.urlopen(req, timeout=3) as r:
            return f"{base}/?key={d['key']}" if json.loads(r.read()).get("app") == install.NAME else None
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        return None


def open_page(page: str = "") -> None:
    """Open setup in the browser, starting it if needed. page: "plate" for the build plate check."""
    import webbrowser

    url = running()
    if url:
        webbrowser.open(url + (f"#{page}" if page else ""))
        return
    install.start("setup", *(["--page", page] if page else []))
    for _ in range(40):  # wait until it's there, so a failure is reported instead of silence
        time.sleep(0.25)
        if running():
            return
    raise RuntimeError("Setup didn't open. Start 'Setup and calibration' from the Start menu.")


__all__ = ["open_page", "running", "settings"]
