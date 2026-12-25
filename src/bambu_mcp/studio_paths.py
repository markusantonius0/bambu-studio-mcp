"""Where Bambu Studio is installed."""

from __future__ import annotations

import os
from pathlib import Path

_PLACES = (r"%ProgramFiles%\Bambu Studio", r"%ProgramW6432%\Bambu Studio", r"%LOCALAPPDATA%\Programs\Bambu Studio")


def studio_exe() -> Path:
    env = os.environ.get("BAMBU_MCP_STUDIO_EXE")
    if env:
        return Path(env)
    places = [Path(os.path.expandvars(p)) / "bambu-studio.exe" for p in _PLACES]
    found = next((p for p in places if p.exists()), None) or _from_registry()
    return found or places[0]


def _from_registry() -> Path | None:
    """Installed somewhere else: ask Windows' list of installed programs."""
    import winreg

    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, base, 0, winreg.KEY_READ | view) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                            hit = _exe_of(sub, winreg)
                            if hit:
                                return hit
            except OSError:
                continue
    return None


def _exe_of(key, winreg) -> Path | None:
    def val(n: str) -> str:
        try:
            return str(winreg.QueryValueEx(key, n)[0])
        except OSError:
            return ""

    if not val("DisplayName").lower().startswith("bambu studio"):
        return None
    for folder in (val("InstallLocation"), val("UninstallString").strip('"').rpartition("\\")[0]):
        exe = Path(folder.strip('"')) / "bambu-studio.exe" if folder else None
        if exe and exe.exists():
            return exe
    return None


def resources_dir() -> Path:
    return studio_exe().parent / "resources"


def profiles_dir() -> Path:
    env = os.environ.get("BAMBU_MCP_PROFILES_DIR")
    return Path(env) if env else resources_dir() / "profiles" / "BBL"


def printers_dir() -> Path:
    return resources_dir() / "printers"
