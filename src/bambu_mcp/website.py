"""Start the optional website (a Node program) and keep its log. Started as python -m bambu_mcp.website."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from . import config, install, settings

FOLDER = config.DATA_DIR / "website"
PID_FILE = FOLDER / "process.json"
LOG_FILE = FOLDER / "log.txt"


def _name_of(pid: int) -> str:
    from .studio_ui.device import _exe_name

    return _exe_name(pid)


def stop() -> bool:
    """Stop the website this package started (checked by name, since process numbers get reused)."""
    try:
        pid = int(json.loads(PID_FILE.read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError):
        return False
    PID_FILE.unlink(missing_ok=True)
    if _name_of(pid) != "node.exe":
        return False
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return True


def main() -> int:
    site, node = install.website_dir(), install.node_exe()
    if site is None or node is None:
        print("The website isn't installed.")
        return 1
    FOLDER.mkdir(parents=True, exist_ok=True)
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2_000_000:
        LOG_FILE.replace(LOG_FILE.with_suffix(".old.txt"))
    env = {
        **os.environ,
        "SITE_DATA": str(FOLDER), "SITE_JOBS": str(config.JOBS_DIR),
        "SITE_MCP": json.dumps(install.command("server")), "SITE_SECRET": json.dumps(install.command("secret")),
        "SITE_INFO": json.dumps(install.command("info")),
    }
    with LOG_FILE.open("ab") as log:
        p = subprocess.Popen([node, str(site / "server.js")], cwd=site, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        settings.write_json(PID_FILE, {"pid": p.pid})
        return p.wait()


if __name__ == "__main__":
    sys.exit(main())
