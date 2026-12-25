"""Where this copy is installed, and how its parts are started."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

NAME = "Bambu Studio MCP"
SERVER = "bambu-studio"  # the name AI apps show


def app_root() -> Path | None:
    """The installed program's folder, or None when run from the source code."""
    root = Path(sys.executable).resolve().parent.parent
    return root if (root / "installed.txt").exists() else None


def _python(windowless: bool = False) -> str:
    exe = Path(sys.executable)
    return str(exe.with_name("pythonw.exe" if windowless else "python.exe"))


def command(module: str, *args: str, windowless: bool = False) -> list[str]:
    """-I: a PYTHONPATH or other Python setting on the PC can't get in the way."""
    return [_python(windowless), "-I", "-m", f"bambu_mcp.{module}", *args]


def start(module: str, *args: str) -> subprocess.Popen:
    """Start a part in the background, independent of this program."""
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:  # AI apps can end everything they started; break away where that's allowed
        return subprocess.Popen(command(module, *args, windowless=True), close_fds=True, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return subprocess.Popen(command(module, *args, windowless=True), close_fds=True, creationflags=flags,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def website_dir() -> Path | None:
    root = app_root()
    d = root / "website" if root else Path(__file__).resolve().parents[2] / "website"
    return d if (d / "server.js").exists() else None


def node_exe() -> str | None:
    import shutil

    root = app_root()
    if root:
        n = root / "node" / "node.exe"
        return str(n) if n.exists() else None
    return shutil.which("node")
