"""Everything that is off until the user turns it on, and starting parts with Windows."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from .. import config, install, power, secret, settings

STARTUP = {
    "bed_guard": ("Bambu Studio MCP bed guard", "bedguard"),
    "privacy": ("Bambu Studio MCP privacy screen", "privacy.screen"),
    "website": ("Bambu Studio MCP website", "website"),
}
SITE_FILE = config.DATA_DIR / "website" / "config.json"
SITE_PORT = 8128


class ExtraError(RuntimeError):
    pass


# ---------------------------------------------------------------- start with Windows


def _startup_folder() -> Path:
    env = os.environ.get("BAMBU_MCP_STARTUP_DIR")  # tests
    if env:
        return Path(env)
    from win32com.client import Dispatch

    return Path(Dispatch("WScript.Shell").SpecialFolders("Startup"))


def _shortcut(what: str) -> Path:
    return _startup_folder() / f"{STARTUP[what][0]}.lnk"


def starts_with_windows(what: str) -> bool:
    return _shortcut(what).exists()


def set_startup(what: str, on: bool) -> None:
    link = _shortcut(what)
    if not on:
        link.unlink(missing_ok=True)
        return
    from win32com.client import Dispatch

    cmd = install.command(STARTUP[what][1], windowless=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    s = Dispatch("WScript.Shell").CreateShortcut(str(link))
    s.TargetPath = cmd[0]
    s.Arguments = subprocess.list2cmdline(cmd[1:])
    s.WorkingDirectory = str(Path(cmd[0]).parent)
    s.Save()


# ---------------------------------------------------------------- state


def state() -> dict[str, Any]:
    s = settings.load()
    a1 = s["printer"]["model"] == "Bambu Lab A1"
    site = _site()
    return {
        "a1": a1,
        "plug": {"on": s["features"]["plug"], "url": s["plug"]["url"], "entity": s["plug"]["entity"], "has_token": bool(s["plug"]["token"])},
        "auto_eject": s["features"]["auto_eject"],
        "bed_guard": s["features"]["bed_guard"],
        "collection": {"on": s["features"]["collection"], "name": s["collection_name"]},
        "privacy": {"combo_set": (config.DATA_DIR / "privacy_combo.json").exists(), "on": starts_with_windows("privacy")},
        "website": {
            "installed": install.website_dir() is not None and install.node_exe() is not None,
            "password_set": bool(site.get("password")), "lan": bool(site.get("lan")), "startup": starts_with_windows("website"),
            "running": site_running(), "url": f"http://localhost:{SITE_PORT}", "phone_urls": phone_urls() if site.get("lan") else [],
        },
    }


# ---------------------------------------------------------------- switches


def set_plug(on: bool, url: str = "", entity: str = "", token: str = "") -> dict[str, Any]:
    if not on:
        settings.save({"features": {"plug": False}})
        return {"ok": True}
    url = url.strip().rstrip("/")
    if not re.fullmatch(r"https?://[^\s/]+(?::\d+)?(?:/[^\s]*)?", url):
        raise ExtraError("The Home Assistant address should look like http://homeassistant.local:8123")
    if not re.fullmatch(r"switch\.[a-z0-9_]+", entity.strip()):
        raise ExtraError("The plug's entity should look like switch.printer_plug")
    old = settings.load()
    saved = secret.protect(token.strip()) if token.strip() else old["plug"]["token"]
    if not saved:
        raise ExtraError("Enter a Home Assistant token.")
    settings.save({"features": {"plug": True}, "plug": {"url": url, "entity": entity.strip(), "token": saved}})
    try:
        plug = power.plug_state()
    except (power.PowerError, KeyError, TypeError) as e:
        settings.save({"features": {"plug": old["features"]["plug"]}, "plug": old["plug"]})
        raise ExtraError(f"The plug couldn't be read, so nothing was changed. {e}") from None
    return {"ok": True, "plug": plug}


def set_feature(name: str, on: bool, **opts: Any) -> dict[str, Any]:
    if name in settings.A1_ONLY and on and settings.load()["printer"]["model"] != "Bambu Lab A1":
        raise ExtraError("This works on the A1 only.")
    if name == "collection":
        title = str(opts.get("name") or "").strip()
        if on and not 1 <= len(title) <= 32:
            raise ExtraError("Give the collection a name of up to 32 letters.")
        settings.save({"features": {"collection": on}, **({"collection_name": title} if on else {})})
    elif name == "bed_guard":
        if on and not all(settings.check(c) for c in ("status", "temps")):
            raise ExtraError("Finish the Printer check first: the bed guard acts on the temperatures it reads.")
        settings.save({"features": {"bed_guard": on}})
        set_startup("bed_guard", on)
        if on:
            install.start("bedguard")  # when it's switched off, it stops by itself
    elif name == "auto_eject":
        settings.save({"features": {"auto_eject": on}})
    elif name == "privacy":
        if on and not (config.DATA_DIR / "privacy_combo.json").exists():
            raise ExtraError("Set the unlock keys first.")
        set_startup("privacy", on)
        if on:
            install.start("privacy.screen")
    else:
        raise ExtraError(f"Unknown extra {name}")
    return {"ok": True}


def privacy_window(what: str) -> dict[str, Any]:
    """The privacy screen's own small console: set the unlock keys, or try it for 30 seconds."""
    arg = {"keys": "--set-combo", "try": "--test"}[what]
    subprocess.Popen(install.command("privacy.screen", arg), creationflags=subprocess.CREATE_NEW_CONSOLE)
    return {"ok": True}


# ---------------------------------------------------------------- website


def _site() -> dict[str, Any]:
    try:
        return json.loads(SITE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def hash_password(pw: str) -> dict[str, Any]:
    salt = secrets.token_bytes(16)
    n, r, p = 2**15, 8, 1
    h = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=128 * n * r * 2)
    return {"n": n, "r": r, "p": p, "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(h).decode()}


def set_website(password: str | None = None, lan: bool | None = None, startup: bool | None = None) -> dict[str, Any]:
    site = _site()
    if password is not None:
        if len(password) < 10:
            raise ExtraError("Use at least 10 characters. A few random words work well.")
        site["password"] = hash_password(password)
        site["session_key"] = secrets.token_hex(32)  # signs out every phone
    if lan is not None:
        if lan and not site.get("password"):
            raise ExtraError("Set a password first.")
        site["lan"] = lan
    site.setdefault("port", SITE_PORT)
    settings.write_json(SITE_FILE, site)
    if startup is not None:
        set_startup("website", startup)
    if site_running() and (password is not None or lan is not None):
        start_website()  # restart with the new settings
    return {"ok": True}


def site_running() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{_site().get('port', SITE_PORT)}/health", timeout=1.5) as r:
            return json.loads(r.read()).get("app") == "bambu-studio-website"
    except (OSError, ValueError):
        return False


def start_website() -> dict[str, Any]:
    if not _site().get("password"):
        raise ExtraError("Set a password first.")
    stop_website()
    install.start("website")
    for _ in range(40):
        time.sleep(0.25)
        if site_running():
            return {"ok": True}
    raise ExtraError(f"The website didn't start. Its log is in {config.DATA_DIR / 'website' / 'log.txt'}")


def stop_website() -> dict[str, Any]:
    from .. import website

    website.stop()
    return {"ok": True}


def phone_urls() -> list[str]:
    """Addresses phones on the home network can use."""
    out = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if re.match(r"(192\.168|10|172\.(1[6-9]|2\d|3[01]))\.", ip) and ip not in out:
                out.append(ip)
    except OSError:
        pass
    return [f"http://{ip}:{_site().get('port', SITE_PORT)}" for ip in out]


# ---------------------------------------------------------------- uninstall


def remove_everywhere() -> list[str]:
    problems = []
    for what in STARTUP:
        try:
            set_startup(what, False)
        except Exception as e:  # noqa: BLE001 - carry on with the others
            problems.append(f"{STARTUP[what][0]}: {e}")
    try:
        stop_website()
    except Exception as e:  # noqa: BLE001
        problems.append(f"website: {e}")
    return problems
