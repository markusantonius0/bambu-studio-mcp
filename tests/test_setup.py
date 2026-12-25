"""The setup pages' server: who may use it, what it saves, and that nothing prints without both ticks."""

import json
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

from bambu_mcp import calibration, camera, config, imgio, monitor, settings
from bambu_mcp.setup import extras, server, steps

studio = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setenv("BAMBU_MCP_STARTUP_DIR", str(tmp_path / "startup"))
    monkeypatch.setattr(extras, "site_running", lambda: False)
    s = server.SetupServer(port=0)
    t = threading.Thread(target=s.serve, daemon=True)
    t.start()

    def ask(path, body=None, key=s.key, host=None, origin=f"http://127.0.0.1:{s.port}"):
        h = {"Host": host or f"127.0.0.1:{s.port}"}
        if key:
            h["X-Setup-Key"] = key
        if body is not None and origin:
            h["Origin"] = origin
        r = urllib.request.Request(f"http://127.0.0.1:{s.port}{path}", headers=h, data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(r, timeout=20) as a:
                return a.status, a.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def do(action, /, **args):
        code, raw = ask(f"/api/do/{action}", args)
        d = json.loads(raw)
        while "task" in d:
            t = json.loads(ask(f"/api/task/{d['task']}")[1])
            if t["state"] in ("done", "failed"):
                return t.get("result") or {"error": t.get("error")}
            time.sleep(0.05)
        return d if code < 400 else {"error": d["error"]}

    ask.do, ask.app = do, s
    yield ask
    s.close()
    t.join(5)


def test_only_this_pc_with_the_key(web):
    assert web.app.http.server_address[0] == "127.0.0.1"
    assert web("/api/state")[0] == 200
    assert web("/api/state", key=None)[0] == 403 and web("/api/state", key="x")[0] == 403 and web("/", key=None)[0] == 403
    assert web("/?key=wrong", key=None)[0] == 403
    assert web("/api/state", host="evil.example:80")[0] == 403  # a name pointed at this PC
    assert web("/api/do/models", {}, origin="http://evil.example")[0] == 403
    assert web("/api/do/models", {}, origin=None)[0] == 403
    assert web("/api/do/models", {}, key=None)[0] == 403


def test_files_outside_are_not_served(web):
    for bad in ("/../steps.py", "/..%2f..%2fsettings.py", "/picture/../../x.png", "/picture/settings.json", "/picture/%2e%2e/%2e%2e/x.png", "/server.py"):
        assert web(bad)[0] in (400, 404), bad
    assert web("/app.js")[0] == 200


@studio
def test_choosing_another_printer_forgets_old_checks(web):
    settings.save({"checks": dict.fromkeys(("status", "temps", "camera", "send"), True), "calibration": {"camera": "done"}, "features": {"bed_guard": True}})
    assert web.do("save_printer", model="Bambu Lab A1", nozzle="0.6")["ok"]
    assert settings.check("send")  # same printer, other nozzle
    assert web.do("save_printer", model="Bambu Lab P1S", nozzle="0.4")["ok"]
    s = settings.load()
    assert not any(s["checks"].values()) and not any(s["calibration"].values()) and not s["features"]["bed_guard"]
    assert s["printer"]["process"].startswith("0.20mm") and "A1" not in s["printer"]["process"] and config.DEFAULT_MACHINE == "Bambu Lab P1S 0.4 nozzle"
    assert "error" in web.do("save_printer", model="Bambu Lab P1S", nozzle="9")


def test_errors_reach_the_page(web, monkeypatch):
    monkeypatch.setitem(server.SLOW, "check_status", lambda: (_ for _ in ()).throw(RuntimeError("Camera didn't start")))
    assert web.do("check_status") == {"error": "Camera didn't start"}
    assert "Traceback" in (config.DATA_DIR / "setup-errors.txt").read_text(encoding="utf-8")
    assert "error" in web.do("nonsense")


def _sheet(tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    settings.write_json(steps.SHEET_FILE, {"job_dir": str(job), "token": "t", "printer": "Bambu Lab A1", "sent": False})
    return imgio.write(config.DATA_DIR / "plate_checks" / "plate-20270101-120000.png", np.zeros((9, 9, 3), np.uint8))


def test_sheet_prints_only_with_both_ticks_and_a_fresh_picture(web, tmp_path, monkeypatch):
    import os

    from bambu_mcp.studio_ui import send

    sent = []
    monkeypatch.setattr(send, "send", lambda d, t: sent.append((d, t)) or {"printer_started": True, "stage": "Printing"})
    pic = _sheet(tmp_path)
    for a in ({"yes": False, "plate_ok": True}, {"yes": True, "plate_ok": False}, {"yes": "true", "plate_ok": True}):
        assert "Tick both" in web.do("sheet_print", file=pic.name, **a)["error"]
    assert "too old" in web.do("sheet_print", yes=True, plate_ok=True, file="plate-1.png")["error"]
    os.utime(pic, (time.time() - 3600,) * 2)
    assert "too old" in web.do("sheet_print", yes=True, plate_ok=True, file=pic.name)["error"]
    assert sent == []
    os.utime(pic)
    assert web.do("sheet_print", yes=True, plate_ok=True, file=pic.name)["started"] and len(sent) == 1
    assert monitor.verify_plate_check("user")  # that check is used up


@studio
def test_marks_clicked_to_calibration(web, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    d = web.do("sheet_slice")
    assert d["grams"] < 5 and d["filament"] == config.DEFAULT_FILAMENT
    from bambu_mcp.gcode import parse_gcode

    tp = parse_gcode(f"{d['job_dir']}/plate_1.gcode")
    truth = camera.look_at(eye=(-40, -60, 190), target=(128, 128, -20), fov_deg=85, bed_ref_y=tp.end_y)
    truth.ref_z = tp.end_z
    px, _ = truth.project(np.array(calibration.sheet_marks(tp, (256, 256))))
    imgio.write(steps.FRAMES / "sheet.png", np.zeros((720, 1280, 3), np.uint8))
    assert "error" in web.do("camera_fit", clicks=px[:5].tolist())
    r = web.do("camera_fit", clicks=px.tolist())
    assert r["good"] and web(r["picture"])[0] == 200
    assert web.do("camera_accept")["ok"] and settings.load()["calibration"]["camera"] == "done"
    assert camera.current_camera().calibrated
    config.CALIBRATION_FILE.unlink()


def test_damaged_settings_start_again(tmp_path):
    settings.path().write_text("{oops", encoding="utf-8")
    s = server.SetupServer(port=0)
    assert "damaged" in s.notice and settings.load()["printer"]["model"] == ""
    s.http.server_close()


def test_plug_is_tested_before_it_counts(web, monkeypatch):
    from bambu_mcp import power

    def down():
        raise power.PowerError("can't be reached")

    monkeypatch.setattr(power, "plug_state", down)
    assert "nothing was changed" in web.do("set_plug", on=True, url="http://ha.local:8123", entity="switch.x", token="abc")["error"]
    assert not settings.feature("plug") and settings.load()["plug"]["token"] == ""
    monkeypatch.setattr(power, "plug_state", lambda: "on")
    assert web.do("set_plug", on=True, url="http://ha.local:8123/", entity="switch.x", token="abc")["plug"] == "on"
    assert settings.feature("plug") and "abc" not in settings.path().read_text(encoding="utf-8").replace("switch.x", "")
    assert "error" in web.do("set_plug", on=True, url="file:///c:/x", entity="switch.x", token="abc")
    assert "token" not in json.dumps(web.do("extras")["plug"]).replace("has_token", "")


def test_website_needs_a_password_before_the_network(web):
    assert "password" in web.do("set_website", lan=True)["error"]
    assert "10 characters" in web.do("set_website", password="short")["error"]
    assert web.do("set_website", password="correct horse battery")["ok"]
    assert web.do("set_website", lan=True)["ok"]
    text = extras.SITE_FILE.read_text(encoding="utf-8")
    assert "correct horse" not in text and json.loads(text)["lan"] is True


def test_start_with_windows_and_uninstall(web):
    extras.set_startup("website", True)
    assert extras.starts_with_windows("website")
    assert extras.remove_everywhere() == [] and not extras.starts_with_windows("website")


def test_a1_extras_refused_elsewhere(web, choose):
    choose("Bambu Lab P1S")
    assert "A1 only" in web.do("set_feature", name="auto_eject", on=True)["error"]
    choose("Bambu Lab A1")
    assert "Printer check" in web.do("set_feature", name="bed_guard", on=True)["error"]
