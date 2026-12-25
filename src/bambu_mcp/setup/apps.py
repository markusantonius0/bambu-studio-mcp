"""Connect AI apps to the server: show the change, back the file up, add or remove the entry.

Only the "bambu-studio" entry is ever touched. A settings file that can't be read is left alone.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import install

NAME = install.SERVER


class AppError(RuntimeError):
    pass


def server() -> tuple[str, list[str]]:
    cmd = install.command("server")
    return cmd[0], cmd[1:]


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _entry(**extra: Any) -> dict[str, Any]:
    cmd, args = server()
    return {"command": cmd, "args": args, **extra}


@dataclass(frozen=True)
class App:
    id: str
    name: str
    restart: str  # what to do so the app notices
    kind: str  # "json", "toml", "claude-code"


APPS = [
    App("claude-desktop", "Claude (desktop app)", "Quit Claude completely (right-click its icon near the clock, then Quit) and open it again.", "json"),
    App("claude-code", "Claude Code", "Start a new session.", "claude-code"),
    App("codex", "Codex", "Start a new session.", "toml"),
    App("gemini", "Gemini CLI", "Start a new session.", "json"),
    App("cursor", "Cursor", "Restart Cursor, then check Settings > MCP.", "json"),
    App("vscode", "VS Code (Copilot)", "Restart VS Code, then start the server from its MCP list if it asks.", "json"),
    App("lmstudio", "LM Studio", "Restart LM Studio and switch the server on beside the chat.", "json"),
]


def app(app_id: str) -> App:
    a = next((a for a in APPS if a.id == app_id), None)
    if a is None:
        raise AppError(f"Unknown app {app_id}")
    return a


def files(a: App) -> list[Path]:
    """The settings files to change. Several for Claude: its Microsoft Store build reads a private copy."""
    home = _home()
    if a.id == "claude-desktop":
        name = "claude_desktop_config.json"
        roaming = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "Claude"
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "Packages"
        store = [p / "LocalCache" / "Roaming" / "Claude" / name for p in sorted(local.glob("Claude_*"))] if local.is_dir() else []
        return [roaming / name, *store] if roaming.is_dir() or store else []
    folder, name = {
        "codex": (".codex", "config.toml"), "gemini": (".gemini", "settings.json"), "cursor": (".cursor", "mcp.json"),
        "vscode": (".copilot", "mcp-config.json"), "lmstudio": (".lmstudio", "mcp.json"),
    }[a.id]
    return [home / folder / name]


def _claude_exe() -> str | None:
    own = _home() / ".local" / "bin" / "claude.exe"
    return str(own) if own.exists() else shutil.which("claude")


def found(a: App) -> bool:
    """Does the app look installed?"""
    if a.id == "claude-code":
        return _claude_exe() is not None
    if a.id == "vscode":
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        return shutil.which("code") is not None or (local / "Programs" / "Microsoft VS Code").is_dir() or files(a)[0].parent.is_dir()
    return any(f.parent.is_dir() for f in files(a))


def entry(a: App) -> dict[str, Any]:
    if a.id == "gemini":
        return _entry(timeout=900_000)  # ms: sending a print can take several minutes
    if a.id == "vscode":
        return {"type": "stdio", **_entry(), "tools": ["*"]}
    return _entry()


# ---------------------------------------------------------------- text in, text out (tested on their own)


def add_json(text: str, value: dict[str, Any]) -> str:
    data = _load_json(text)
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise AppError("its mcpServers part isn't a list of servers")
    servers[NAME] = value
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def remove_json(text: str) -> str:
    data = _load_json(text)
    if isinstance(data.get("mcpServers"), dict):
        data["mcpServers"].pop(NAME, None)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _load_json(text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise AppError(f"it can't be read ({e})") from None
    if not isinstance(data, dict):
        raise AppError("it isn't a settings file")
    return data


_TABLE = re.compile(r'^\[\s*mcp_servers\s*\.\s*(?:"bambu-studio"|\'bambu-studio\'|bambu-studio)\s*(?:\.[^\]]*)?\][^\n]*\n(?:(?!\[)[^\n]*(?:\n|\Z))*', re.M)


def _check_toml(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise AppError(f"it can't be read ({e})") from None


def remove_toml(text: str) -> str:
    _check_toml(text)
    out = _TABLE.sub("", text)
    if NAME in (_check_toml(out).get("mcp_servers") or {}):
        raise AppError(f"it holds {NAME} in a form that can't be changed safely")
    return out


def add_toml(text: str, value: dict[str, Any]) -> str:
    base = remove_toml(text).rstrip()
    block = (f"[mcp_servers.{NAME}]\ncommand = {json.dumps(value['command'], ensure_ascii=False)}\nargs = {json.dumps(value['args'], ensure_ascii=False)}\n"
             "startup_timeout_sec = 60\ntool_timeout_sec = 900\n")
    out = (base + "\n\n" if base else "") + block
    before, after = _check_toml(text), _check_toml(out)
    after["mcp_servers"].pop(NAME)
    (before.get("mcp_servers") or {}).pop(NAME, None)
    if (after.get("mcp_servers") or {}) != (before.get("mcp_servers") or {}):
        raise AppError("the change would touch other entries")
    return out


# ---------------------------------------------------------------- what the setup page uses


def _read(f: Path) -> str:
    return f.read_bytes().decode("utf-8-sig").replace("\r\n", "\n") if f.exists() else ""


def _source(a: App, f: Path) -> Path:
    """Claude's Store build reads the ordinary file until its own copy exists, so a new copy starts from that."""
    first = files(a)[0]
    return first if not f.exists() and first.exists() else f


def _has_entry(a: App, text: str) -> bool:
    """Is our entry really in it? The file may well mention bambu-studio.exe for other reasons."""
    try:
        data = _check_toml(text) if a.kind == "toml" else _load_json(text)
    except AppError:
        if f'"{NAME}"' in text or f".{NAME}]" in text:
            raise AppError("its settings file can't be read; take the bambu-studio entry out by hand") from None
        return False
    servers = data.get("mcp_servers" if a.kind == "toml" else "mcpServers")
    return isinstance(servers, dict) and NAME in servers


def is_added(a: App) -> bool:
    if a.kind == "claude-code":
        try:
            return NAME in (_load_json(_read(_home() / ".claude.json")).get("mcpServers") or {})
        except AppError:
            return False
    try:
        fs = files(a)
        if a.kind == "toml":
            return bool(fs) and NAME in (_check_toml(_read(fs[0])).get("mcp_servers") or {})
        return bool(fs) and all(NAME in (_load_json(_read(f)).get("mcpServers") or {}) for f in fs)
    except (AppError, UnicodeDecodeError):
        return False


def claude_code_command() -> list[str]:
    cmd, args = server()
    return ["claude", "mcp", "add", "--scope", "user", "--transport", "stdio", NAME, "--", cmd, *args]


def paste_text(a: App | None = None) -> str:
    """For an app that has to be set up by hand."""
    if a and a.kind == "toml":
        return add_toml("", entry(a))
    if a and a.kind == "claude-code":
        return subprocess.list2cmdline(claude_code_command())
    return json.dumps({"mcpServers": {NAME: entry(a) if a else _entry()}}, indent=2, ensure_ascii=False)


def describe(a: App) -> dict[str, Any]:
    return {"id": a.id, "name": a.name, "found": found(a), "added": is_added(a), "restart": a.restart,
            "files": [str(f) for f in files(a)] if a.kind != "claude-code" else [], "paste": paste_text(a)}


def add(app_id: str) -> dict[str, Any]:
    a = app(app_id)
    if a.kind == "claude-code":
        exe = _claude_exe()
        if not exe:
            raise AppError("Claude Code wasn't found. Run the command yourself in a terminal where 'claude' works.")
        _claude(exe, "remove", "--scope", "user", NAME)  # an older entry; fails quietly if there's none
        r = _claude(exe, *claude_code_command()[2:])
        if r.returncode:
            raise AppError(f"Claude Code said: {(r.stderr or r.stdout).strip()[:300]}")
        return {"added": True, "restart": a.restart}
    fs = files(a)
    if not fs:
        raise AppError(f"{a.name} wasn't found on this PC. Install and open it once, or paste the text yourself.")
    change = add_toml if a.kind == "toml" else add_json
    return {"added": True, "backups": _change(a, fs, lambda t: change(t, entry(a))), "restart": a.restart}


def remove(app_id: str) -> dict[str, Any]:
    a = app(app_id)
    if a.kind == "claude-code":
        exe = _claude_exe()
        if exe and is_added(a):
            _claude(exe, "remove", "--scope", "user", NAME)
        return {"removed": True}
    fs = [f for f in files(a) if f.exists() and _has_entry(a, _read(f))]
    return {"removed": True, "backups": _change(a, fs, remove_toml if a.kind == "toml" else remove_json)}


def remove_everywhere() -> list[str]:
    """For the uninstaller: take the entry out of every app. Returns what couldn't be changed."""
    problems = []
    for a in APPS:
        try:
            remove(a.id)
        except Exception as e:  # noqa: BLE001 - carry on with the others
            problems.append(f"{a.name}: {e}")
    return problems


def _claude(exe: str, *args: str) -> subprocess.CompletedProcess:
    args = args if args[0] == "mcp" else ("mcp", *args)
    return subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                          creationflags=subprocess.CREATE_NO_WINDOW, cwd=str(_home()))


def _change(a: App, fs: list[Path], change) -> list[str]:
    new = []  # work everything out first: either all files change or none
    for f in fs:
        try:
            new.append((f, change(_read(_source(a, f)))))
        except UnicodeDecodeError:
            raise AppError(f"{f} wasn't changed: it isn't ordinary text.") from None
        except AppError as e:
            raise AppError(f"{f} wasn't changed: {e}. Repair the file, or paste the text yourself.") from None
    backups = []
    for f, text in new:
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists():
            b = f.with_name(f"{f.name}.backup-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(f, b)
            backups.append(str(b))
        tmp = f.with_name(f.name + ".bambu-tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, f)
    return backups
