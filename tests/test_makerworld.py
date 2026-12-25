"""MakerWorld client: parsing real API answers, no network."""

import copy
import json
import urllib.error
from pathlib import Path

import pytest

from bambu_mcp import makerworld as mw
from bambu_mcp import settings

FIX = Path(__file__).parent / "fixtures" / "makerworld"


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


CODES = {"A1": "N2S", "A1 mini": "N1", "P1S": "C12"}


def _instance(design, made_for, also=(), nozzle=0.4):
    """A copy of the fixture's first profile, made for `made_for`, also running on `also`."""
    i = copy.deepcopy(design["instances"][0])
    mi = i["extention"]["modelInfo"]
    mi["compatibility"] = {"devModelName": CODES[made_for], "devProductName": made_for, "nozzleDiameter": nozzle}
    mi["otherCompatibility"] = [{"devModelName": CODES[p], "devProductName": p, "nozzleDiameter": nozzle} for p in also]
    return i


def test_parse_search_hits():
    hits = [mw.parse_hit(h) for h in _load("search_cable_clip.json")["hits"]]
    assert len(hits) == 5
    assert hits[0].id == 438261
    assert hits[0].title.startswith("Cable clips")
    assert hits[0].creator == "A Designer"
    assert hits[0].downloads > 0
    assert hits[0].blocked is None


def test_parse_model_profiles():
    m = mw.parse_model(_load("design_438261.json"))
    assert m.id == 438261 and m.creator == "A Designer"
    assert m.url == "https://makerworld.com/en/models/438261"
    assert len(m.profiles) == 9
    p = next(p for p in m.profiles if p.id == 343656)
    assert p.title == "0.2mm layer, 2 walls, 20% infill"
    assert p.time_s == 534
    assert p.grams == 1
    assert p.filaments == [{"type": "PLA", "color": "#00AE42", "grams": 1.0}]
    assert p.made_for == "A1 mini"
    assert "A1" in p.also_runs_on
    assert p.fits == "also runs on A1"
    assert "simplest clip" in m.summary_text and "<p>" not in m.summary_text
    assert m.pictures and all(u.startswith("https://") for u in m.pictures)


def test_a1_profiles_and_labels():
    d = _load("design_438261.json")
    d["instances"] = [
        _instance(d, "P1S"),
        _instance(d, "A1 mini", also=["A1"]),
        _instance(d, "A1"),
        _instance(d, "A1 mini", also=["A1"], nozzle=0.6),  # the user's A1 has a 0.4 mm nozzle
    ]
    for n, i in enumerate(d["instances"]):
        i["id"] = n
    m = mw.parse_model(d)
    assert [p.id for p in m.profiles] == [2, 1, 0, 3]
    assert [p.fits for p in m.profiles] == ["made for A1", "also runs on A1", None, None]


def test_fits_follows_the_users_printer(choose):
    d = _load("design_438261.json")
    d["instances"] = [_instance(d, "A1"), _instance(d, "A1", also=["P1S"]), _instance(d, "P1S")]
    choose("Bambu Lab P1S")
    m = mw.parse_model(d)
    assert [p.fits for p in m.profiles] == ["made for P1S", "also runs on P1S", None]
    choose("Bambu Lab P1S", "0.6")
    assert [p.fits for p in m.profiles] == [None] * 3


def test_download_refused_for_paid():
    assert mw.blocked_reason({"paidSetting": {"isPaid": True}})
    # "Exclusive" is MakerWorld's badge for models published only there; they're free.
    assert mw.blocked_reason({"isExclusive": True, "paidSetting": {"isPaid": False}}) is None
    assert mw.blocked_reason({"isPointRedeemable": True})
    assert mw.blocked_reason({"is_point_redeemable": True})
    assert mw.blocked_reason(_load("design_438261.json")) is None  # paidSetting {"isPaid": False}
    assert mw.parse_model({**_load("design_438261.json"), "paidSetting": {"isPaid": True}}).blocked


def test_nsfw_hits_dropped():
    hit = _load("search_cable_clip.json")["hits"][0]
    assert mw.parse_hit({**hit, "nsfw": True}) is None


def test_sort_hits():
    hits = [mw.parse_hit(h) for h in _load("search_cable_clip.json")["hits"]]
    assert mw.sort_hits(hits, "relevance") == hits
    by_dl = mw.sort_hits(hits, "downloads")
    assert [h.downloads for h in by_dl] == sorted((h.downloads for h in hits), reverse=True)


def test_api_errors_are_plain(monkeypatch):
    def down(*a, **k):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(mw.urllib.request, "urlopen", down)
    with pytest.raises(mw.MakerWorldError, match="MakerWorld"):
        mw.fetch_json("design-service/design/1")

    class Resp:
        status = 200

        def read(self):
            return b"not json"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mw.urllib.request, "urlopen", lambda *a, **k: Resp())
    with pytest.raises(mw.MakerWorldError, match="MakerWorld"):
        mw.fetch_json("design-service/design/1")


def test_contact_sheet_layout():
    import numpy as np

    imgs = [np.full((300, 400, 3), 200, np.uint8) for _ in range(6)] + [None]
    sheet = mw.contact_sheet(imgs, cols=5, cell=220)
    assert sheet.shape == (2 * 220, 5 * 220, 3)
    # cell 7 (row 2, col 2) had no image: plain grey apart from its number
    cell7 = sheet[220 + 60 : 440 - 10, 220 + 10 : 440 - 10]
    assert (cell7 == 128).mean() > 0.9


def test_fetch_image_rejects_other_hosts(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no network call for other hosts")

    monkeypatch.setattr(mw.urllib.request, "urlopen", boom)
    assert mw.fetch_image("https://example.com/x.png") is None
    assert mw.fetch_image("file:///C:/Windows/win.ini") is None


# ---------------------------------------------------------------- download (Studio side, pure parts)


def test_pick_hit_requires_title_and_creator():
    from bambu_mcp.studio_ui.makerworld import pick_hit

    links = [("Cable Winder for Chargers & Earphones Only 6 g", "Pacutzu"), ("Cable Winder", "someone")]
    assert pick_hit(links, "Cable Winder for Chargers & Earphones Only 6 g", "Pacutzu") == 0
    assert pick_hit(links, "cable  winder for chargers & earphones only 6 g ", "pacutzu") == 0  # spacing/case
    assert pick_hit(links, "Cable Winder", "Pacutzu") is None  # same title, other creator
    assert pick_hit(links + links[:1], "Cable Winder for Chargers & Earphones Only 6 g", "Pacutzu") is None  # ambiguous


def test_download_dir_slug(tmp_path, monkeypatch):
    from bambu_mcp import config
    from bambu_mcp.studio_ui.makerworld import new_download_dir

    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)
    d = new_download_dir("Cable Winder for Chargers & Earphones Only 6 g")
    assert d.parent == tmp_path and d.is_dir()
    stamp, slug = d.name.split("-mw-")
    assert len(stamp) == 15 and slug.startswith("cable_winder_for_chargers_earphones") and len(slug) <= 40
    assert new_download_dir("绕线器").name.endswith("-mw-model")  # no ascii words


def test_downloaded_file_found(tmp_path):
    import os
    import time

    from bambu_mcp.studio_ui.makerworld import downloaded_file

    t0 = time.time()
    old = tmp_path / "old.3mf"
    old.write_bytes(b"x")
    os.utime(old, (t0 - 100, t0 - 100))
    assert downloaded_file(tmp_path, t0) is None
    new = tmp_path / "bobina_cablu.3mf"
    new.write_bytes(b"y")
    assert downloaded_file(tmp_path, t0) == new


def test_download_refused_before_studio(monkeypatch):
    from bambu_mcp import server
    from bambu_mcp.studio_ui import makerworld as smw

    paid = mw.parse_model({**_load("design_438261.json"), "paidSetting": {"isPaid": True}})
    monkeypatch.setattr(mw, "model", lambda i: paid)

    def never(*a, **k):
        raise AssertionError("Studio must not be touched")

    monkeypatch.setattr(smw, "download", never)
    monkeypatch.setattr(smw, "open_model_page", never)
    assert "error" in server.makerworld_download(438261, 343656)
    free = mw.parse_model(_load("design_438261.json"))
    monkeypatch.setattr(mw, "model", lambda i: free)
    assert "error" in server.makerworld_download(438261, 999)  # no such profile


def test_only_the_unsaved_changes_prompt_is_answered():
    from bambu_mcp.studio_ui.makerworld import is_unsaved_prompt

    q = "The current project has unsaved changes. Would you like to save before continuing?"
    assert is_unsaved_prompt("Bambu Studio - Save", [q, "Remember my choice."])
    assert not is_unsaved_prompt("Bambu Studio - Save", ["Overwrite the file?"])
    assert not is_unsaved_prompt("Some other window", [q])


def test_failed_download_leaves_no_empty_job(tmp_path, monkeypatch):
    from bambu_mcp import config, server
    from bambu_mcp.studio_ui import makerworld as smw

    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(mw, "model", lambda i: mw.parse_model(_load("design_438261.json")))
    monkeypatch.setattr("bambu_mcp.studio_ui.preview.own_window", lambda *a, **k: 1)

    def fail(*a, **k):
        raise smw.StudioMakerWorldError("Studio isn't signed in")

    monkeypatch.setattr(smw, "download", fail)
    r = server.makerworld_download(438261, 343656)
    assert "signed in" in r["error"]
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- slicing a downloaded project


def _project(path, settings):
    import zipfile

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        if settings is not None:
            z.writestr("Metadata/project_settings.config", json.dumps(settings))


def test_set_project_plate_type(tmp_path):
    import zipfile

    from bambu_mcp import slicing

    src, dst = tmp_path / "model.3mf", tmp_path / "input_1.3mf"
    _project(src, {"curr_bed_type": "Cool Plate", "layer_height": "0.2"})
    slicing.set_project_plate_type(src, dst, "Textured PEI Plate")
    with zipfile.ZipFile(dst) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        assert cfg == {"curr_bed_type": "Textured PEI Plate", "layer_height": "0.2"}
        assert z.read("3D/3dmodel.model") == b"<model/>"
    with zipfile.ZipFile(src) as z:  # the download itself is untouched
        assert json.loads(z.read("Metadata/project_settings.config"))["curr_bed_type"] == "Cool Plate"
    bare = tmp_path / "bare.3mf"
    _project(bare, None)
    with pytest.raises(slicing.SliceError):
        slicing.set_project_plate_type(bare, tmp_path / "x.3mf", "Textured PEI Plate")
    with pytest.raises(ValueError):
        slicing.set_project_plate_type(src, tmp_path / "y.3mf", "Glass")


def test_active_print_carries_makerworld(tmp_path):
    from bambu_mcp.studio_ui.send import active_record

    (tmp_path / "job.json").write_text(json.dumps({
        "time_s": 965, "layers": 16,
        "makerworld": {"model_id": 3655525, "profile_id": 4194795, "title": "Cable Winder"},
    }))
    rec = active_record(tmp_path, "2026-11-23T19:30:00", "A2")
    assert rec["makerworld"] == {"model_id": 3655525, "profile_id": 4194795, "title": "Cable Winder"}
    assert rec["job"] == tmp_path.name and rec["ams_slot"] == "A2" and rec["layers"] == 16
    (tmp_path / "job.json").write_text(json.dumps({"time_s": 1, "layers": 2}))
    assert "makerworld" not in active_record(tmp_path, "2026-11-23T19:30:00", "")


# ---------------------------------------------------------------- "My prints" collection


def _st(stage, layer=5, total=16, pct=30, job="20261123-192538-cable_winder"):
    from bambu_mcp.studio_ui.device import DeviceStatus

    return DeviceStatus(200, 220, 65, 65, layer, total, pct, stage, job)


ACTIVE = {"job": "20261123-192538-cable_winder", "makerworld": {"model_id": 3655525, "profile_id": 4194795, "title": "Cable Winder"}}


def test_pending_only_after_successful_finish():
    printing = _st("Printing")
    done = mw.finished_print(printing, _st("Finished", layer=16, pct=100), ACTIVE)
    assert done["model_id"] == 3655525 and done["title"] == "Cable Winder" and done["job"] == ACTIVE["job"]
    assert mw.finished_print(printing, _st("Canceled", layer=None, total=None, pct=None), ACTIVE) is None
    assert mw.finished_print(printing, _st("Failed", layer=None, total=None, pct=None), ACTIVE) is None
    assert mw.finished_print(printing, _st("Finished", pct=100), {**ACTIVE, "job": "other"}) is None
    assert mw.finished_print(printing, _st("Finished", pct=100), {"job": ACTIVE["job"]}) is None  # not from MakerWorld
    assert mw.finished_print(None, _st("Finished", pct=100), ACTIVE) is None
    assert mw.finished_print(_st("Finished", pct=100), _st("Finished", pct=100), ACTIVE) is None  # no transition


def test_note_pending_dedupes(tmp_path, monkeypatch):
    from bambu_mcp import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    e = {"model_id": 3655525, "title": "Cable Winder", "job": "j", "finished_at": "2026-11-23T20:00:00"}
    assert mw.note_pending(e) is True
    assert mw.note_pending({**e, "job": "j2"}) is False  # already waiting
    assert [p["model_id"] for p in mw.pending()] == [3655525]
    mw.mark_collected(3655525)
    assert mw.pending() == []
    assert mw.note_pending(e) is False  # printed again: already in the collection
    assert mw.note_pending(None) is False


def test_bedguard_notes_a_finished_makerworld_print(tmp_path, monkeypatch):
    from bambu_mcp import bedguard, config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr("bambu_mcp.studio_ui.send.active_print", lambda: ACTIVE)
    settings.save({"features": {"collection": True}, "collection_name": "My prints"})
    events = []
    monkeypatch.setattr(bedguard, "log_event", lambda ev, **k: events.append(ev))
    bedguard.note_finished_makerworld(_st("Printing"), _st("Finished", layer=16, pct=100))
    assert [p["model_id"] for p in mw.pending()] == [3655525]
    assert events == ["makerworld_finished"]
    bedguard.note_finished_makerworld(_st("Printing"), _st("Printing", layer=6))  # still printing: nothing
    assert events == ["makerworld_finished"]


def test_collection_ticks():
    from bambu_mcp.studio_ui.makerworld import collection_ticks

    # Picker for a model in no collection: Default pre-ticked.
    boxes = [("Default Collection", True), ("My prints", False)]
    assert collection_ticks(boxes, "My prints", saved_elsewhere=False) == (["My prints", "Default Collection"], False)
    # Already in "My prints": nothing to do.
    assert collection_ticks([("Default Collection", False), ("My prints", True)], "My prints", False) == ([], True)
    # The user had saved it somewhere themselves: only add ours, leave theirs alone.
    assert collection_ticks([("Default Collection", True), ("My prints", False)], "My prints", saved_elsewhere=True) == (["My prints"], False)
    assert collection_ticks([("Favourites", True), ("Default Collection", False), ("My prints", False)], "My prints", True) == (["My prints"], False)
    # Not there yet: it has to be created first.
    assert collection_ticks([("Default Collection", True)], "My prints", False) == (None, False)


def test_never_presses_boost_or_follow():
    from bambu_mcp.studio_ui import makerworld as smw

    class El:
        def __init__(self, name, cls=""):
            self.element_info = type("I", (), {"name": name, "class_name": cls})()
            self.pressed = False

        def invoke(self):
            self.pressed = True

    for el in (El("Follow"), El("", "js-boost-entry MuiBox-root"), El("Like"), El("Share")):
        with pytest.raises(smw.StudioMakerWorldError):
            smw._invoke(el)
        assert not el.pressed
    ok = El("Download and Open")
    smw._invoke(ok)
    assert ok.pressed


def test_parse_collection_box():
    from bambu_mcp.studio_ui.makerworld import parse_box

    assert parse_box("Default Collection Default Private 0 models") == ("Default Collection", 0)
    assert parse_box("My prints Private 1 model") == ("My prints", 1)
    assert parse_box("Favourites Public 12 models") == ("Favourites", 12)
    assert parse_box("odd name") == ("odd name", None)


def test_saved_elsewhere_rule():
    from bambu_mcp.studio_ui.makerworld import saved_elsewhere

    # Default pre-ticked but empty: only MakerWorld's suggestion.
    assert saved_elsewhere([("Default Collection", 0, True), ("My prints", 0, False)]) is False
    # Default ticked and not empty: maybe the user's own save, leave it.
    assert saved_elsewhere([("Default Collection", 4, True)]) is True
    assert saved_elsewhere([("Default Collection", 0, False), ("Favourites", 3, True)]) is True


class _Page:
    def __init__(self, s):
        self.s = s

    def read(self):
        return self.s


def _collect_setup(tmp_path, monkeypatch, status):
    from bambu_mcp import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr("bambu_mcp.studio_ui.printer.device_page", lambda *a, **k: _Page(status))
    monkeypatch.setattr(mw, "model", lambda i: mw.parse_model({**_load("design_438261.json"), "id": i}))
    settings.save({"features": {"collection": True}, "collection_name": "My prints"})
    mw.note_pending({"model_id": 1, "title": "A", "job": "j1", "finished_at": "t"})
    mw.note_pending({"model_id": 2, "title": "B", "job": "j2", "finished_at": "t"})


def test_collect_pending_refuses_while_printing(tmp_path, monkeypatch):
    from bambu_mcp import server
    from bambu_mcp.studio_ui import makerworld as smw

    _collect_setup(tmp_path, monkeypatch, _st("Printing"))
    monkeypatch.setattr(smw, "add_to_collection", lambda *a, **k: pytest.fail("no Studio work mid-print"))
    r = server.makerworld_collect_pending()
    assert "error" in r and len(mw.pending()) == 2


def test_collect_pending_adds_and_keeps_failures(tmp_path, monkeypatch):
    from bambu_mcp import server
    from bambu_mcp.studio_ui import makerworld as smw

    _collect_setup(tmp_path, monkeypatch, _st("", layer=None, total=None, pct=None, job="N/A"))
    monkeypatch.setattr("bambu_mcp.studio_ui.preview.own_window", lambda *a, **k: 1)

    def add(pid, m, name):
        if m.id == 2:
            raise smw.StudioMakerWorldError("picker didn't open")
        return "added"

    monkeypatch.setattr(smw, "add_to_collection", add)
    r = server.makerworld_collect_pending()
    assert [a["title"] for a in r["added"]] == ["A"]
    assert r["failed"][0]["title"] == "B" and "picker" in r["failed"][0]["why"]
    assert [p["model_id"] for p in mw.pending()] == [2] and r["left"] == 1


def test_finish_matches_the_printers_own_job_name():
    # A MakerWorld project prints under its own title, with "&" doubled by Studio.
    active = {**ACTIVE, "printer_job": "Cable Winder for Chargers && Earphones Only 6 g"}
    printing = _st("Printing", job="Cable Winder for Chargers && Earphones Only 6 g")
    done = _st("Finished", layer=16, pct=100, job="Cable Winder for Chargers && Earphones Only 6 g")
    assert mw.finished_print(printing, done, active)["model_id"] == 3655525
    assert mw.finished_print(printing, done, ACTIVE) is None  # without the printer's name: no match


def test_finish_with_a_blank_stage_counts():
    # A finished print can end as stage "" at 16/16, 100 %.
    active = {**ACTIVE, "printer_job": "Cable Winder"}
    printing = _st("Printing", layer=16, pct=93, job="Cable Winder")
    assert mw.finished_print(printing, _st("", layer=16, total=16, pct=100, job="Cable Winder"), active)
    assert mw.finished_print(printing, _st("", layer=None, total=None, pct=None, job="Cable Winder"), active) is None  # stopped, no progress left
    assert mw.finished_print(printing, _st("Canceled", layer=8, total=16, pct=50, job="Cable Winder"), active) is None


def test_parse_collection_box_with_a_cover_link():
    from bambu_mcp.studio_ui.makerworld import parse_box

    # Once a collection holds a model, its label starts with the cover's URL.
    url = "https://makerworld.bblmw.com/makerworld/model/US9453d519e99a8d/design/22a75266dfa74d18.png"
    assert parse_box(f"{url} My prints Private 1 models") == ("My prints", 1)
    assert parse_box(f"{url} Default Collection Default Private 1 models") == ("Default Collection", 1)
