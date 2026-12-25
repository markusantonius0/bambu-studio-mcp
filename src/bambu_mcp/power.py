"""The printer's power, through a smart plug in Home Assistant. Optional: without one everything else works.

Rules:
- Never cut power while a print runs or is paused: that ends the print.
- Turn off only once the nozzle is below COOL_C, so the hotend fan has done its job.
- A restart may clear an error (e.g. a camera stuck on "malfunctioning"). The server may do that by
  itself only when the printer is idle, at most once per AUTO_GAP_S, and says so afterwards.
- If the printer's state can't be read, it might still be printing from its own storage: then power
  is cut only when the user confirms nothing is printing.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime

from . import config, settings

COOL_C = 50  # nozzle must be below this before power is cut
COOL_WAIT_S = 600
OFF_S = 15  # how long the printer stays off during a restart
ONLINE_WAIT_S = 240  # how long to wait for Studio to see the printer again
AUTO_GAP_S = 3600  # the server's own restarts: at most one per hour
HISTORY_FILE = config.DATA_DIR / "power_restarts.json"


class PowerError(RuntimeError):
    pass


def configured() -> bool:
    return settings.feature("plug")


def _cfg() -> dict:
    from . import secret

    if not configured():
        raise PowerError("No smart plug is set up. The user can add one in Setup and calibration > Extras.")
    p = settings.load()["plug"]
    if not (p["url"] and p["entity"] and p["token"]):
        raise PowerError("The smart plug's setup isn't complete. Open Setup and calibration > Extras.")
    try:
        return {**p, "token": secret.unprotect(p["token"])}
    except secret.SecretError as e:
        raise PowerError(f"Smart plug: {e}") from None


def _call(method: str, path: str, body: dict | None = None) -> object:
    c = _cfg()
    req = urllib.request.Request(
        c["url"].rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {c['token']}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise PowerError(f"Home Assistant answered {e.code} for {path}") from None
    except (urllib.error.URLError, OSError) as e:
        raise PowerError(f"Home Assistant can't be reached at {c['url']} ({e})") from None


def entity() -> str:
    return _cfg()["entity"]


def plug_state() -> str:
    """'on', 'off' or 'unavailable' (Home Assistant's view of the plug)."""
    return str(_call("GET", f"/api/states/{entity()}")["state"])


def plug_is_on() -> bool | None:
    """True when the plug is on or no plug is set up, False when it's off, None when Home Assistant
    can't say. With a plug, Bambu Studio is opened only while this is True."""
    if not configured():
        return True
    try:
        state = plug_state()
    except PowerError:
        return None
    return {"on": True, "off": False}.get(state)


def _switch(on: bool) -> str:
    _call("POST", f"/api/services/switch/turn_{'on' if on else 'off'}", {"entity_id": entity()})
    want = "on" if on else "off"
    deadline = time.time() + 15
    while (s := plug_state()) != want and time.time() < deadline:
        time.sleep(1)
    if s != want:
        raise PowerError(f"The plug stayed '{s}' after switching it {want}")
    return s


# ---------------------------------------------------------------- decisions (pure, tested)


def off_blocker(st: dict | None, user_confirmed: bool) -> str | None:
    """Why power must not be cut now, or None. `st` is printer.status() or None if unreadable."""
    if st is None:
        if user_confirmed:
            return None
        return (
            "The printer's state can't be read, so it might still be printing from its own storage. "
            "Ask the user to confirm nothing is printing, then call again with user_confirmed=True."
        )
    if st.get("state") in ("printing", "paused") or st.get("hold"):
        return f"The printer is {st.get('state')} ({st.get('job') or 'a print'}): cutting power would end the print."
    return None


def auto_blocker(history: list[float], now: float) -> str | None:
    """The server's own restarts: at most one per AUTO_GAP_S."""
    recent = [t for t in history if now - t < AUTO_GAP_S]
    if recent:
        return (
            f"The printer was already restarted automatically {int((now - max(recent)) / 60)} min ago. "
            "Tell the user instead of restarting again."
        )
    return None


# ---------------------------------------------------------------- printer side


def _status() -> dict | None:
    from .studio_ui import printer

    try:
        return printer.status()
    except Exception:  # noqa: BLE001 - unreachable printer / Studio not ready
        return None


def _cool_down(st: dict) -> dict:
    """Wait until the nozzle is below COOL_C (switching its heater off if it's still set)."""
    from .studio_ui import printer

    if (st.get("nozzle") or 0) < COOL_C:
        return st
    if st.get("nozzle_target"):
        printer.set_temperature("nozzle", 0)
    deadline = time.time() + COOL_WAIT_S
    while time.time() < deadline:
        time.sleep(15)
        st = _status() or st
        if (st.get("nozzle") or 0) < COOL_C:
            return st
    raise PowerError(f"The nozzle is still {st.get('nozzle')} C after {COOL_WAIT_S // 60} min; not cutting power")


def _wait_online() -> dict | None:
    deadline = time.time() + ONLINE_WAIT_S
    while time.time() < deadline:
        time.sleep(15)
        st = _status()
        if st is not None:
            return st
    return None


def _history() -> list[float]:
    try:
        return list(json.loads(HISTORY_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


def _log(kind: str, **data) -> None:
    from .bedguard import log_event

    log_event(kind, **data)


# ---------------------------------------------------------------- actions


def power_on(wait: bool = True) -> dict:
    before = plug_state()
    _switch(True)
    _log("power", action="on", before=before)
    out: dict = {"ok": True, "plug": "on", "was": before}
    if wait and before != "on":
        st = _wait_online()
        out["printer"] = st or f"not seen by Studio yet after {ONLINE_WAIT_S} s (it may still be starting)"
    return out


def power_off(reason: str, user_confirmed: bool = False) -> dict:
    before = plug_state()
    if before == "off":
        return {"ok": True, "plug": "off", "note": "already off"}
    st = _status()
    blocker = off_blocker(st, user_confirmed)
    if blocker:
        return {"ok": False, "refused": blocker, "plug": before}
    if st is not None:
        _cool_down(st)
    _switch(False)
    _log("power", action="off", reason=reason, user_confirmed=user_confirmed)
    return {"ok": True, "plug": "off", "was": before}


def restart(reason: str, automatic: bool, user_confirmed: bool = False) -> dict:
    """Power-cycle the printer. automatic=True when the server does it on its own (once per hour,
    printer idle; user_confirmed is ignored then)."""
    now = time.time()
    st = _status()
    blocker = off_blocker(st, user_confirmed and not automatic)
    if not blocker and automatic:
        blocker = auto_blocker(_history(), now)
    if blocker:
        return {"ok": False, "refused": blocker}
    if plug_state() == "on":
        if st is not None:
            _cool_down(st)
        _switch(False)
        time.sleep(OFF_S)
    _switch(True)
    if automatic:
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_FILE.write_text(json.dumps([t for t in _history() if now - t < 86400] + [now]), encoding="utf-8")
    back = _wait_online()
    _log("power_restart" if automatic else "power", action="restart", reason=reason,
         back_online=back is not None, at=datetime.now().isoformat(timespec="seconds"))
    out = {"ok": True, "restarted": True, "back_online": back is not None, "printer": back}
    if automatic:
        out["tell_user"] = f"Tell the user the printer was restarted automatically: {reason}"
    return out
