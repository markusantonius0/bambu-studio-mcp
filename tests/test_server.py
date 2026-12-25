"""The server as an AI app sees it: started as its own program, over stdio."""

import json
import re
import time

import pytest

from bambu_mcp import config, monitor, settings
from mcp_client import everything

studio = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")

ALWAYS = {
    "makerworld_search", "makerworld_model", "makerworld_download", "list_presets", "lookup_setting", "read_guide",
    "analyze_model", "slice_model", "open_in_studio", "studio_preview", "list_jobs", "send_print", "ask_user_plate_check",
    "check_build_plate", "get_status", "get_camera_frame", "check_print", "pause_and_hold", "stop_print", "resume_print",
    "set_temperature", "render_expected_view", "calibrate_camera",
}


@studio
def test_plain_setup(start):
    c = start()
    tools, text = everything(c)
    assert c.hello["serverInfo"]["name"] == "bambu-studio"
    assert {t["name"] for t in tools} == ALWAYS
    assert "Bambu Lab A1 (0.4 mm nozzle, 256 x 256 x 256 mm, open frame" in c.hello["instructions"]
    sl = next(t for t in tools if t["name"] == "slice_model")
    assert "eject" not in sl["inputSchema"]["properties"] and "eject" not in sl["description"]
    assert not re.search(r"\bowner\b|\bMark\b|\bClaude\b|Auto-eject|smart plug", text), re.search(r".{40}(\bowner\b|\bMark\b|\bClaude\b|Auto-eject|smart plug).{40}", text)


@studio
def test_every_extra_on(start):
    settings.save({"features": {"plug": True, "auto_eject": True, "bed_guard": True, "collection": True}, "collection_name": "My prints"})
    c = start()
    tools, text = everything(c)
    assert {t["name"] for t in tools} == ALWAYS | {"printer_power", "makerworld_collect_pending"}
    assert "eject" in next(t for t in tools if t["name"] == "slice_model")["inputSchema"]["properties"]
    for part in ("Auto-eject", "Bed guard", "smart plug", '"My prints"'):
        assert part in text
    assert not re.search(r"\bowner\b|\bMark\b|\bClaude\b", text)


def test_the_ai_reads_why_something_failed(start):
    r, text = start().tool("set_temperature", heater="bed", celsius=60)
    assert r["isError"] and "Printer check" in text


def test_before_setup_the_ai_can_say_what_to_do(start):
    settings.path().unlink()
    c = start()
    assert "Setup and calibration" in c.hello["instructions"]
    r, text = c.tool("get_status")
    assert r["isError"] and "Setup and calibration" in text


def test_unchecked_printer_is_never_sent_to(tmp_path, monkeypatch):
    from bambu_mcp.studio_ui import send

    monkeypatch.setattr(send, "_prepare", lambda *a: pytest.fail("must not open Studio"))
    with pytest.raises(settings.SetupNeeded, match="Printer check"):
        send.send(tmp_path, "token")


def test_stopping_is_for_the_user_and_two_step():
    from bambu_mcp import server

    assert "ONLY when the user has asked" in server.stop_print.__doc__ and "confirm_code" in server.stop_print.__doc__


def test_monitoring_plan_doesnt_assume_schedules():
    from bambu_mcp.server import _monitoring_plan

    long = _monitoring_plan("j", 3 * 3600)["instruction"]
    assert long.startswith("If you can create scheduled tasks") and "90 minutes" in long and 'check_print(job="j")' in long
    assert _monitoring_plan("j", 1800)["plan"] == "on request"


def test_plate_check_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "PLATE_CHECK_FILE", tmp_path / "pc.json")
    pic = tmp_path / "plate-20270101-120000.png"
    monitor._record("a", pic, by="ai")
    assert monitor.verify_plate_check("a") is None and monitor.verify_plate_check("b")
    assert "hasn't ticked" in monitor.verify_plate_check("user")  # the AI can't tick for the user
    monitor.user_confirmed_plate(pic)
    assert monitor.verify_plate_check("user") is None
    rec = json.loads((tmp_path / "pc.json").read_text())
    (tmp_path / "pc.json").write_text(json.dumps({**rec, "time": time.time() - 3600}))
    assert "15 minutes" in monitor.verify_plate_check("user")
    monitor.used_plate_check()  # one check, one print
    assert monitor.verify_plate_check("user")


def test_window_goes_back_afterwards_also_when_a_tool_fails(monkeypatch):
    from bambu_mcp import server
    from bambu_mcp.studio_ui import preview, printer

    tucked = []
    monkeypatch.setattr(preview, "tuck_away", lambda: tucked.append(1))
    monkeypatch.setattr(printer, "status", lambda: {"state": "idle"})
    assert server.get_status() == {"state": "idle"} and tucked == [1]

    def broken():
        raise RuntimeError("no Studio")

    monkeypatch.setattr(printer, "status", broken)
    with pytest.raises(RuntimeError, match="signed in"):
        server.get_status()
    assert tucked == [1, 1]
