"""Printer power through Home Assistant: never cut power mid-print."""

import pytest

from bambu_mcp import power, secret, settings


def test_never_cut_power_during_a_print():
    assert power.off_blocker({"state": "printing", "job": "cube"}, user_confirmed=True)
    assert power.off_blocker({"state": "paused"}, user_confirmed=True)
    assert power.off_blocker({"state": "idle", "hold": {"reason": "x"}}, user_confirmed=False)
    assert power.off_blocker({"state": "idle"}, user_confirmed=False) is None
    assert power.off_blocker({"state": "Finished"}, user_confirmed=False) is None


def test_unreadable_printer_needs_the_owners_word():
    assert "might still be printing" in power.off_blocker(None, user_confirmed=False)
    assert power.off_blocker(None, user_confirmed=True) is None


def test_automatic_restarts_at_most_hourly():
    now = 1_000_000.0
    assert power.auto_blocker([], now) is None
    assert power.auto_blocker([now - 600], now)
    assert power.auto_blocker([now - power.AUTO_GAP_S - 1], now) is None


def test_automatic_restart_ignores_owner_confirmation_when_state_unknown(monkeypatch):
    monkeypatch.setattr(power, "_status", lambda: None)
    monkeypatch.setattr(power, "_switch", lambda on: pytest.fail("must not switch"))
    out = power.restart("camera", automatic=True, user_confirmed=True)
    assert not out["ok"] and "might still be printing" in out["refused"]


def test_power_off_refused_mid_print(monkeypatch):
    monkeypatch.setattr(power, "plug_state", lambda: "on")
    monkeypatch.setattr(power, "_status", lambda: {"state": "printing", "job": "cube"})
    monkeypatch.setattr(power, "_switch", lambda on: pytest.fail("must not switch"))
    out = power.power_off("user asked", user_confirmed=True)
    assert not out["ok"] and "end the print" in out["refused"]


def test_without_a_plug_everything_else_goes_on(monkeypatch):
    monkeypatch.setattr(power, "_call", lambda *a, **k: pytest.fail("no Home Assistant to ask"))
    assert not power.configured() and power.plug_is_on() is True
    with pytest.raises(power.PowerError, match="No smart plug"):
        power.power_on()


def test_a_plug_that_cant_be_read_stops(monkeypatch):
    settings.save({"features": {"plug": True}, "plug": {"url": "http://localhost:1", "entity": "switch.printer", "token": secret.protect("abc")}})
    assert power._cfg()["token"] == "abc" and power.entity() == "switch.printer"

    def down(*a, **k):
        raise power.PowerError("can't be reached")

    monkeypatch.setattr(power, "_call", down)
    assert power.plug_is_on() is None
    settings.save({"plug": {"token": ""}})
    with pytest.raises(power.PowerError, match="isn't complete"):
        power._cfg()


def test_token_is_encrypted_on_disk():
    settings.save({"plug": {"token": secret.protect("very-secret-token")}})
    assert "very-secret-token" not in settings.path().read_text(encoding="utf-8")
    with pytest.raises(secret.SecretError):
        secret.unprotect("AAAA")
