"""Pure logic for the privacy screen (no Win32 calls), so it can be unit tested."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

# Left/right modifier VKs reported by low-level hooks -> generic VK
_GENERIC = {0xA0: 0x10, 0xA1: 0x10, 0xA2: 0x11, 0xA3: 0x11, 0xA4: 0x12, 0xA5: 0x12, 0x5C: 0x5B}
MODIFIERS = {0x10, 0x11, 0x12, 0x5B}  # shift, ctrl, alt, win
IDLE_REARM_S = 600


def normalize_vk(vk: int) -> int:
    return _GENERIC.get(vk, vk)


def combo_hash(vks: set[int] | frozenset[int]) -> str:
    key = "+".join(str(v) for v in sorted(normalize_vk(v) for v in vks))
    return hashlib.sha256(f"bambu-privacy:{key}".encode()).hexdigest()


def validate_combo(vks: set[int]) -> None:
    vks = {normalize_vk(v) for v in vks}
    if len(vks) < 3:
        raise ValueError("Use at least 3 keys held together")
    if not vks & MODIFIERS:
        raise ValueError("Include at least one of Ctrl, Alt, Shift or Win")
    if not vks - MODIFIERS:
        raise ValueError("Include at least one non-modifier key")


class ComboMatcher:
    """Tracks held keys; feed() returns True on the key-down that completes the combo."""

    def __init__(self, target_hash: str):
        self.target = target_hash
        self.held: set[int] = set()

    def feed(self, vk: int, down: bool) -> bool:
        vk = normalize_vk(vk)
        if down:
            if vk in self.held:
                return False  # auto-repeat
            self.held.add(vk)
            return combo_hash(self.held) == self.target
        self.held.discard(vk)
        return False

    def reset(self) -> None:
        self.held.clear()


def should_block(injected: bool, armed: bool) -> bool:
    """Swallow physical input while armed; software input (automation) passes."""
    return armed and not injected


class State:
    """Arming state machine."""

    def __init__(self) -> None:
        self.armed = False
        self.was_remote = False
        self.last_physical_input = 0.0

    def on_tick(self, now: float, remote: bool, arm_requested: bool) -> None:
        if remote:
            self.armed = False
        elif self.was_remote:
            self.armed = True  # RDP session handed back to the console (tscon)
        elif arm_requested:
            self.armed = True
        elif not self.armed and now - self.last_physical_input > IDLE_REARM_S:
            self.armed = True
        self.was_remote = remote

    def on_physical_input(self, now: float) -> None:
        self.last_physical_input = now

    def on_combo(self, now: float) -> None:
        self.armed = not self.armed
        self.last_physical_input = now


def load_combo_hash(path: Path) -> str | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))["combo_sha256"]
    except (OSError, KeyError, json.JSONDecodeError):
        return None


def save_combo_hash(path: Path, h: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"combo_sha256": h}), encoding="utf-8")
