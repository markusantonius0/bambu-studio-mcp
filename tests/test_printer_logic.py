"""Logic of the phase-2 printer pieces that doesn't need Studio running."""

import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("pywinauto")
cv2 = pytest.importorskip("cv2")

from bambu_mcp import hold
from bambu_mcp.studio_ui.device import DeviceStatus

FIX = Path(__file__).parent / "fixtures"


def st(noz_t=220, stage="Printing", layer=10, total=30, pct=40, bed_t=65):
    return DeviceStatus(220, noz_t, 65, bed_t, layer, total, pct, stage, "job")


def test_is_paused():
    from bambu_mcp.studio_ui.printer import is_paused

    assert not is_paused(st())
    assert is_paused(st(noz_t=90))  # standby while stage text lags
    assert is_paused(st(stage="Pause"))
    assert not is_paused(st(noz_t=0, stage="", layer=30, pct=100))  # finished


BY_OBJECT_NOTE = "The current printer does not support timelapse in Instant Mode\nwhen printing By-Object."
WANTED_OFF = {"Timelapse": "off", "Auto Bed Leveling": "off", "Flow Dynamics Calibration": "off"}


def test_send_dialog_ok_when_everything_is_as_wanted():
    from bambu_mcp.studio_ui.send import dialog_problems

    assert dialog_problems(True, [], dict(WANTED_OFF), WANTED_OFF) == []


def test_by_object_timelapse_note_and_greyed_switch_dont_block():
    from bambu_mcp.studio_ui.send import dialog_problems

    switches = {**WANTED_OFF, "Timelapse": None}  # greyed out: no green frame to read
    assert dialog_problems(True, [BY_OBJECT_NOTE], switches, WANTED_OFF) == []


def test_unreadable_timelapse_still_blocks_without_the_by_object_note():
    from bambu_mcp.studio_ui.send import dialog_problems

    switches = {**WANTED_OFF, "Timelapse": None}
    assert dialog_problems(True, [], switches, WANTED_OFF) == ["Timelapse is unreadable, wanted off"]


def test_by_object_note_doesnt_excuse_other_problems():
    from bambu_mcp.studio_ui.send import dialog_problems

    switches = {"Timelapse": "on", "Auto Bed Leveling": None, "Flow Dynamics Calibration": "on"}
    problems = dialog_problems(False, [BY_OBJECT_NOTE, "The printer is busy with another print job."], switches, WANTED_OFF)
    assert problems == [
        "Send is disabled",
        "The printer is busy with another print job.",
        "Timelapse is on, wanted off",
        "Auto Bed Leveling is unreadable, wanted off",
        "Flow Dynamics Calibration is on, wanted off",
    ]


def test_confirm_token_must_match_file(tmp_path):
    from bambu_mcp.studio_ui.send import SendError, check_token

    (tmp_path / "sliced.3mf").write_bytes(b"model")
    tok = hashlib.sha256(b"model").hexdigest()[:16]
    (tmp_path / "job.json").write_text(json.dumps({"confirm_token": tok}))
    assert check_token(tmp_path, tok)["confirm_token"] == tok
    for bad in ("", "0000000000000000"):
        with pytest.raises(SendError):
            check_token(tmp_path, bad)
    (tmp_path / "sliced.3mf").write_bytes(b"changed after the yes")
    with pytest.raises(SendError):
        check_token(tmp_path, tok)


def test_hold_flag_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(hold, "HOLD_FILE", tmp_path / "hold.json")
    assert hold.get_hold() is None
    hold.set_hold(65, "spaghetti")
    assert hold.get_hold()["bed_target"] == 65
    hold.clear_hold()
    assert hold.get_hold() is None


def test_bed_guard_never_resumes_a_held_pause(tmp_path, monkeypatch):
    from bambu_mcp import bedguard

    monkeypatch.setattr(bedguard, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(bedguard, "toast", lambda *a: None)
    monkeypatch.setattr(bedguard, "get_hold", lambda: {"bed_target": 65})
    clicks = []

    class FakePage:
        bed_t = 0

        def read(self):
            return st(noz_t=90, bed_t=self.bed_t)

        def dialogs(self):
            return []

        def set_bed_target(self, c):
            clicks.append(("bed", c))
            self.bed_t = c

        def click_pause_resume(self):
            clicks.append("resume")

    g = bedguard.Guard(expected_bed=65, expected_nozzle=220)
    bedguard.recover(FakePage(), g, bedguard.Action("recover", 65), dry_run=False)
    assert clicks == [("bed", 65)]
    assert json.loads((tmp_path / "events.jsonl").read_text())["held"] is True


def test_match_job_by_active_print(tmp_path, monkeypatch):
    from bambu_mcp import monitor
    from bambu_mcp.studio_ui import send

    monkeypatch.setattr(send, "ACTIVE_FILE", tmp_path / "active.json")
    (tmp_path / "active.json").write_text(json.dumps({"job": "20261122-pt", "job_dir": str(tmp_path), "layers": 30}))
    assert monitor.match_job({"job": "20261122-pt", "total_layers": 30}, None) == tmp_path
    assert monitor.match_job({"job": "Someone else.stl", "total_layers": 30}, None) is None
    assert monitor.match_job({"job": "20261122-pt", "total_layers": 99}, None) is None


def test_camera_rides_with_gantry_z():
    import numpy as np

    from bambu_mcp.camera import look_at

    cam = look_at(eye=(128, 380, 180), target=(128, 100, 0))
    cam.ref_z = 104.0
    p = np.array([[128.0, 128.0, 6.0]])
    raised, _ = cam.project(p, nozzle_z=114.0)  # gantry 10 mm higher
    lowered, _ = cam.project(p - [0, 0, 10.0])  # same as the scene 10 mm lower
    assert np.allclose(raised, lowered)
    plain, _ = cam.project(p)
    assert not np.allclose(raised, plain)


def test_stop_code_rules(tmp_path, monkeypatch):
    import time as _t

    from bambu_mcp.studio_ui import stop

    monkeypatch.setattr(stop, "REQUEST_FILE", tmp_path / "stop.json")
    st = {"job": "cube", "total_layers": 30}
    assert stop.check_code("abc123", st) is not None  # no request yet
    (tmp_path / "stop.json").write_text(json.dumps({"code": "abc123", "time": _t.time(), "job": "cube", "total_layers": 30}))
    assert stop.check_code("abc123", st) is None
    assert stop.check_code("", st) is not None
    assert stop.check_code("ffffff", st) is not None
    assert "different print" in stop.check_code("abc123", {"job": "other", "total_layers": 30})
    (tmp_path / "stop.json").write_text(json.dumps({"code": "abc123", "time": _t.time() - 600, "job": "cube", "total_layers": 30}))
    assert "5 minutes" in stop.check_code("abc123", st)


def test_progress_panel_parsed_by_neighbours():
    from bambu_mcp.studio_ui.device import parse_progress

    plain = ["Printing Progress", "cube", "14min48s", "5.33g", "74", "%", "-3min", "Layer: 25/30", "Printing", "Estimated finish time: 14:13"]
    extra = ["Printing Progress", "Caliper Radius Tool", "24min53s", "7.74g", "file_No pause", "4", "%", "-23min",
             "Layer: 0/40", "Vibration compensation", "Estimated finish time: 15:45"]
    finished = ["Printing Progress", "flange", "1h", "32g", "100", "%", "-0min", "Layer: 323/323", "", "Finished"]
    assert parse_progress(plain) == (25, 30, 74.0, "Printing", "cube")
    assert parse_progress(extra) == (0, 40, 4.0, "Vibration compensation", "Caliper Radius Tool")
    assert parse_progress(finished)[3] == ""


def test_stuck_cleaning_restarts_only_before_first_layer():
    from bambu_mcp.stuckstart import STUCK_S, StartWatch

    w = StartWatch()
    clean = st(stage="Cleaning nozzle tip", layer=0, pct=41)
    assert w.observe(clean, [], 0) is None
    assert w.observe(clean, [], STUCK_S - 60) is None  # 17 min was seen to end fine
    reason = w.observe(clean, [], STUCK_S + 1)
    assert reason and "cleaning" in reason
    assert w.observe(clean, [], STUCK_S + 100) is None  # acts once per start

    # A cancel resets it; the restarted start gets its own timer.
    assert w.observe(st(stage="", layer=None, total=None, pct=None), [], STUCK_S + 200) is None
    assert w.observe(clean, [], STUCK_S + 300) is None

    # The printer's own 1200-8016 box triggers at once, before layer 1 only.
    w2 = StartWatch()
    box = ["The extruder is not extruding normally.\nRefer to the Assistant...", "[1200-8016 090123]"]
    assert w2.observe(clean, box, 0)
    w3 = StartWatch()
    assert w3.observe(st(stage="Printing", layer=5), box, 0) is None
    # Other stages reset the timer.
    w4 = StartWatch()
    w4.observe(clean, [], 0)
    w4.observe(st(stage="Auto bed leveling", layer=0), [], 100)
    assert w4.observe(clean, [], STUCK_S + 50) is None


def test_stuck_restart_any_print_limited(tmp_path):
    from bambu_mcp.stuckstart import MAX_RESTARTS, RESTART_WINDOW_H, own_job, restart_allowed

    now = 1_000_000.0
    assert restart_allowed({}, "someone-elses", now) is None  # any print, not only the server's
    assert "job name" in restart_allowed({}, "N/A", now)
    full = {"cube": [now - 60 * i for i in range(MAX_RESTARTS)]}
    assert "already restarted" in restart_allowed(full, "cube", now)
    assert restart_allowed(full, "other", now) is None
    old = {"cube": [now - RESTART_WINDOW_H * 3600 - 1] * MAX_RESTARTS}
    assert restart_allowed(old, "cube", now) is None  # a later, separate print of the same file

    # the server's own job is resent from its folder; anything else goes through storage.
    (tmp_path / "job.json").write_text("{}")
    (tmp_path / "sliced.3mf").write_bytes(b"x")
    rec = {"job": "cube", "job_dir": str(tmp_path)}
    assert own_job(rec, "cube") == tmp_path
    assert own_job(rec, "flange") is None
    assert own_job(None, "cube") is None


def test_storage_times_and_names():
    from bambu_mcp.studio_ui.storage import name_matches, norm, parse_minutes

    # As Windows OCR read them off the cards / dialog.
    assert parse_minutes("(E) 22m(Olg") == 22
    assert parse_minutes("@ lh37mCCO 33g") == 97
    assert parse_minutes("@ 1 h42mCCO 33g") == 102
    assert parse_minutes("14m48s") == 14
    assert parse_minutes("2h") == 120
    assert parse_minutes("CCO 54g") is None

    assert name_matches("20261121-120916-pause-te...", "20261121-120916-pause-test")
    assert name_matches("20261123-112415-ams lite ...", "20261123-112415-ams_lite_tpu_mod")  # _ read as space
    assert not name_matches("20261121-120916-pause-te...", "20261121-120917-pause-test")
    assert name_matches("H fixed.3mf", "H fixed")  # not truncated: whole name must match
    assert not name_matches("H fixed.3mf", "H fixed 2")
    assert not name_matches("ab...", "abc")  # too short to trust
    assert norm("Flange_l0.gcode.3mf") == norm("flange 10")


def _card(name, minutes, x=0):
    from bambu_mcp.studio_ui.storage import Card

    return Card(name=name, minutes=minutes, info=(x, 0, x + 500, 100), time_text=f"{minutes}m")


def test_storage_choose_card():
    from bambu_mcp.studio_ui.storage import choose_card

    cards = [
        _card("20261121-120916-pause-te...", 14),
        _card("Preliminary Flange - Practice ...", 97),
        _card("20261121-120916-pause-te...", 14, x=600),  # the same file twice counts as one
        _card("Preliminary Flange - Practice ...", 102),
        _card("Preliminary Flange - Practice ...", None),
    ]
    c, why = choose_card(cards, "20261121-120916-pause-test", None)
    assert c is cards[0] and why == "ok"
    c, why = choose_card(cards, "Preliminary Flange - Practice 3", None)
    assert c is None and "more than one" in why  # same truncated name, different files
    c, why = choose_card(cards, "Preliminary Flange - Practice 3", 97)
    assert c is cards[1]  # the remaining time tells them apart (102 is too far)
    c, why = choose_card(cards, "Preliminary Flange - Practice 3", 60)
    assert c is None  # matches none of them by time: don't guess
    c, why = choose_card(cards, "unknown", 10)
    assert c is None and "no file" in why


def test_storage_cards_from_ocr_lines():
    import numpy as np

    from bambu_mcp.studio_ui.storage import Line, cards_from, find_info_bands

    img = np.full((900, 1400, 3), 238, np.uint8)
    img[400:540, 100:690] = 255  # two white name bands, like Studio's cards
    img[400:540, 740:1330] = 255
    img[860:900, 100:690] = 255  # a card cut off at the bottom: ignored
    bands = find_info_bands(img, top=300)
    assert bands == [(100, 400, 690, 540), (740, 400, 1330, 540)]
    lines = [
        Line(124, 420, 300, 450, "20261121-"), Line(320, 420, 600, 450, "120916-pause-te..."),  # split at a hyphen
        Line(124, 490, 200, 520, "14mcc05g"),
        Line(764, 420, 1200, 450, "Preliminary Flange - Practice ..."), Line(764, 490, 900, 520, "@ lh37mCCO 33g"),
    ]
    cards = cards_from(lines, bands)
    assert [(c.name, c.minutes) for c in cards] == [
        ("20261121-120916-pause-te...", 14), ("Preliminary Flange - Practice ...", 97)]


def _ams_image(loaded):
    """The Status page's AMS drawing, simplified: spools A1/A4 on top, A2/A3 below, feed lines to the gap."""
    import numpy as np

    img = np.full((700, 700, 3), 245, np.uint8)
    spools = {"A1": (100, 100, 210, 260), "A4": (300, 100, 410, 260), "A2": (100, 320, 210, 480), "A3": (300, 320, 410, 480)}
    grey = (178, 178, 178)
    for k, (l, t, r, b) in spools.items():
        c = (l + r) // 2
        img[t:b, l:r] = (230, 230, 230)
        if k in ("A1", "A4"):
            img[b:282, c - 2:c + 2] = grey
        else:
            img[298:t, c - 2:c + 2] = grey
    img[280:285, 155:600] = grey
    img[296:300, 155:600] = grey
    if loaded:
        l, t, r, b = spools[loaded]
        c = (l + r) // 2
        y_h = 282 if loaded in ("A1", "A4") else 298
        img[y_h - 4:y_h + 5, c - 4:600] = 0  # thick black run along the gap...
        if loaded in ("A1", "A4"):
            img[b:y_h + 5, c - 4:c + 5] = 0  # ...and up to the loaded spool
        else:
            img[y_h - 4:t + 2, c - 4:c + 5] = 0
    return img, spools


def test_loaded_slot_from_the_ams_drawing():
    import cv2

    from bambu_mcp.studio_ui.storage import loaded_slot

    for slot in ("A1", "A2", "A3", "A4"):
        img, spools = _ams_image(slot)
        assert loaded_slot(img, spools) == slot, slot
    img, spools = _ams_image(None)
    assert loaded_slot(img, spools) is None



def test_own_job_matches_the_printers_own_job_name(tmp_path):
    from bambu_mcp.stuckstart import own_job

    (tmp_path / "job.json").write_text("{}")
    (tmp_path / "sliced.3mf").write_bytes(b"x")
    rec = {"job": "20261123-192538-cable", "job_dir": str(tmp_path), "printer_job": "Cable Winder && Co"}
    assert own_job(rec, "Cable Winder && Co") == tmp_path
    assert own_job(rec, "20261123-192538-cable") == tmp_path


def test_paused_while_changing_filament():
    from bambu_mcp.studio_ui.printer import is_paused

    # Paused by a bed fault at layer 0; the stage text stayed "Changing filament".
    assert is_paused(st(noz_t=90, stage="Changing filament", layer=0, total=16, pct=0))
    assert not is_paused(st(noz_t=220, stage="Changing filament", layer=0, total=16, pct=0))


def _switch_picture(left_green: bool):
    """A drawn On|Off switch: light grey, the chosen half in a green frame."""
    import numpy as np

    img = np.full((80, 400, 3), 255, np.uint8)
    img[25:55, 100:300] = 238
    x = 100 if left_green else 200
    cv2.rectangle(img, (x + 2, 27), (x + 97, 52), (66, 174, 0), 3)
    return img


def test_send_dialog_switches_read_from_a_picture():
    from bambu_mcp.studio_ui.send import switch_state

    assert switch_state(_switch_picture(True), (0, 80), (0, 400)) == "on"
    assert switch_state(_switch_picture(False), (0, 80), (0, 400)) == "off"
    blank = _switch_picture(True)
    blank[:] = 255
    assert switch_state(blank, (0, 80), (0, 400)) is None


def test_only_switches_asked_for_can_stop_a_send():
    from bambu_mcp.studio_ui.send import SendError, dialog_problems, wanted_switches

    seen = {"Timelapse": "on", "Auto Bed Leveling": None}  # a newer printer: leveling has three choices
    assert dialog_problems(True, [], seen, wanted_switches()) == []
    assert dialog_problems(True, [], seen, wanted_switches(timelapse="off")) == ["Timelapse is on, wanted off"]
    assert "unreadable" in dialog_problems(True, [], seen, wanted_switches(bed_leveling="on"))[0]
    assert "no 'Flow" in dialog_problems(True, [], seen, wanted_switches(flow_calibration="on"))[0]
    with pytest.raises(SendError):
        wanted_switches(bed_leveling="maybe")


# ---------------------------------------------------------------- temperatures, for any number of nozzles

T, SLASH = (lambda v: ("Text", v, "")), ("Text", "/", "")


def rows(*pairs):
    """Panel items for (now, target) rows; a target in brackets can't be edited."""
    out = [("Group", "", "")]
    for now, target in pairs:
        out += [T(now), SLASH, T(target[1:-1]) if target.startswith("[") else ("Edit", "Set Temperature", target), ("Image", "°C", "")]
    return [*out, ("Button", "Fan", ""), ("Button", "Lamp", "")]


def test_temperatures_one_nozzle():
    from bambu_mcp.studio_ui.device import parse_temps

    t = parse_temps(rows(("57", "0"), ("23", "40"), ("_", "[_]")), 1)  # the A1: its chamber row is empty
    assert t.nozzles == ((57, 0),) and t.bed == (23, 40) and t.chamber == (None, None)
    t = parse_temps(rows(("220", "220"), ("60", "60")), 1)
    assert t.bed == (60, 60) and t.chamber is None
    assert parse_temps(rows(("_", "_"), ("_", "_")), 1).bed == (None, None)


def test_temperatures_two_nozzles():
    from bambu_mcp.studio_ui.device import parse_temps

    t = parse_temps(rows(("220", "220"), ("30", "0"), ("60", "65"), ("35", "0")), 2)
    assert t.nozzles == ((220, 220), (30, 0)) and t.bed == (60, 65) and t.chamber == (35, 0)
    assert parse_temps(rows(("220", "[220]"), ("30", "0"), ("60", "65")), 2).bed == (60, 65)


@pytest.mark.parametrize("nozzles,count", [(1, 1), (1, 4), (2, 2), (2, 5), (1, 0)])
def test_rows_that_dont_fit_the_printer_are_never_guessed(nozzles, count):
    from bambu_mcp.studio_ui.device import parse_temps

    assert parse_temps(rows(*[("50", "50")] * count), nozzles) is None


class _Edit:
    def __init__(self, log, n):
        self.log, self.n = log, n

    def SetFocus(self):
        self.log.append(f"focus {self.n}")

    def GetCurrentPattern(self, _):
        return self

    def QueryInterface(self, _):
        return self

    def SetValue(self, v):
        self.log.append((self.n, v))


def _page(monkeypatch, items):
    from bambu_mcp.studio_ui import device

    log = []
    page = object.__new__(device.DevicePage)
    page.alive, page.progress = (lambda: True), []
    page.pause_btn = page.stop_btn = None
    page._panel_items = lambda: [(k, n, v, "", _Edit(log, i)) for i, (k, n, v) in enumerate(items)]
    monkeypatch.setattr(device, "_value_iface", lambda: None)
    monkeypatch.setattr(device.time, "sleep", lambda s: None)
    return page, log


def test_bed_target_goes_to_the_bed_on_a_two_nozzle_printer(monkeypatch, choose):
    choose("Bambu Lab H2D")
    items = rows(("220", "220"), ("30", "0"), ("60", "65"), ("35", "0"))
    page, log = _page(monkeypatch, items)
    page.set_bed_target(70)
    page.set_nozzle_target(200, 1)
    edits = [i for i, x in enumerate(items) if x[0] == "Edit"]
    assert [x for x in log if isinstance(x, tuple)] == [(edits[2], "70"), (edits[1], "200")]


def test_wrong_model_chosen_changes_nothing(monkeypatch, choose):
    """An A1 page while an H2D is chosen: the bed row would be taken for the second nozzle."""
    from bambu_mcp.studio_ui.device import StudioNotReady

    choose("Bambu Lab H2D")
    page, log = _page(monkeypatch, rows(("57", "0"), ("23", "40")))
    assert page.read().temps_ok is False and page.read().bed is None
    with pytest.raises(StudioNotReady):
        page.set_bed_target(60)
    assert log == []


def test_set_temperature_limits_and_checks(monkeypatch, choose):
    from bambu_mcp import settings
    from bambu_mcp.studio_ui import printer

    monkeypatch.setattr(printer, "device_page", lambda: pytest.fail("must not reach the printer"))
    with pytest.raises(settings.SetupNeeded):  # not confirmed in the printer check yet
        printer.set_temperature("bed", 60)
    choose("Bambu Lab A1 mini", checks={"temps": True})
    with pytest.raises(ValueError, match="0-80"):
        printer.set_temperature("bed", 100)
    choose("Bambu Lab H2D")
    with pytest.raises(ValueError, match="2 nozzles"):
        printer.set_temperature("nozzle", 200)


def test_pause_works_without_temperatures(monkeypatch):
    """A failing print has to be pausable even if the bed can't be held."""
    from bambu_mcp import settings
    from bambu_mcp.studio_ui import printer

    settings.save({"checks": {"status": True}})
    state = {"stage": "Printing"}

    class Page:
        progress = []

        def read(self):
            return DeviceStatus(None, None, None, None, 5, 30, 20, state["stage"], "job", temps_ok=False)

        def dialogs(self):
            return []

        def click_pause_resume(self):
            state["stage"] = "Paused"

    monkeypatch.setattr(printer, "device_page", lambda: Page())
    r = printer.pause_and_hold("spaghetti")
    assert r["ok"] and r["paused"] and "bed" in r["note"]


def test_job_for_another_printer_is_refused(tmp_path):
    from bambu_mcp.studio_ui.send import wrong_printer

    assert wrong_printer({"settings_used": {"machine": "Bambu Lab A1 0.4 nozzle"}}) is None
    assert "P1S" in wrong_printer({"settings_used": {"machine": "Bambu Lab P1S 0.4 nozzle"}})
    assert "0.6" in wrong_printer({"settings_used": {"machine": "Bambu Lab A1 0.6 nozzle"}})


def test_a_reused_process_number_is_never_killed(monkeypatch):
    """After a restart, Windows can give the saved number of Studio's process to any other program."""
    import os

    from bambu_mcp.studio_ui import preview

    monkeypatch.setattr(preview.subprocess, "run", lambda *a, **k: pytest.fail("must not kill"))
    preview._kill(os.getpid())
