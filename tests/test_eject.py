"""Auto-eject, checked on files only: nothing here talks to the printer or opens Studio's window."""

from pathlib import Path
import hashlib
import json
import re
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
import trimesh

from bambu_mcp import config, eject, slicing
from bambu_mcp.gcode import Layer, Toolpaths

FIX = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
studio = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")


def text(heights="20.00", **over):
    cfg = {
        "printer_model": "Bambu Lab A1", "curr_bed_type": "Textured PEI Plate", "filament_type": "PLA",
        "nozzle_height": "4.76", "extruder_clearance_max_radius": "73", **over,
    }
    return f"; object max height: {heights}\n" + "".join(f"; {k} = {v}\n" for k, v in cfg.items())


def box(h, x=(118, 138), y=(118, 138), top_y=None, feature="Outer wall"):
    """Toolpaths of a box: one line around it per layer. `top_y`: the last layer reaches back this far."""
    layers = []
    zs = [round(z, 2) for z in np.arange(0.2, h + 0.01, 0.2)]
    for i, z in enumerate(zs):
        back = top_y if top_y and i == len(zs) - 1 else y[1]
        c = [(x[0], y[0], z), (x[1], y[0], z), (x[1], back, z), (x[0], back, z)]
        segs = np.array([(c[k], c[(k + 1) % 4]) for k in range(4)], dtype=np.float32)
        layers.append(Layer(i, z, segs, [feature if i == 0 else "Outer wall"] * 4, 0.0))
    return Toolpaths(layers)


def moves(block):
    """(x, y, z, feed) after every G1, starting where the stock end G-code parks."""
    pos = {"X": -48.0, "Y": 180.0, "Z": 256.0}
    out = []
    for line in block.splitlines():
        if line.startswith("G1 "):
            pos.update({k: float(v) for k, v in re.findall(r"([XYZ])(-?[\d.]+)", line)})
            out.append((pos["X"], pos["Y"], pos["Z"]))
    return out


# ---------------------------------------------------------------- the moves


def test_head_never_comes_down_on_a_part():
    p = eject.plan(text(), box(20), [128.0])
    was = (-48.0, 180.0, 256.0)
    for x, y, z in moves(eject.block(p)):
        if z < was[2] and z < 20 + 4.76:
            assert (x, y) == was[:2], "lowers straight down"
            assert y - 138 >= 73, "with the whole head behind the part"
        if (x, y) != was[:2] and z < 20 + 4.76:
            assert x == was[0] and y == eject.Y_FRONT, "low moves only go to the front"
        assert z >= eject.MIN_PUSH_Z and -0.5 <= y <= 254
        was = (x, y, z)


def test_overhang_at_the_top_counts_for_clearance():
    with pytest.raises(eject.TooFarBack) as e:
        eject.plan(text(), box(20, top_y=200), [128.0])
    assert e.value.shift == pytest.approx(200 + 73 - 254)


def test_no_room_to_move_forward():
    with pytest.raises(eject.TooFarBack, match="no room") as e:
        eject.plan(text(), box(20, y=(10, 240)), [128.0])
    assert e.value.shift == 0


def test_flat_part_passes_under_the_head():
    p = eject.plan(text("3.00"), box(3, y=(20, 240)), [128.0])
    assert p.y_back - 240 >= eject.BEHIND


@pytest.mark.parametrize("h, push", [(1.0, 0.5), (1.6, 0.8), (3.0, 1.0), (50.0, 1.0)])
def test_push_height_hits_short_parts(h, push):
    p = eject.plan(text(str(h)), box(h), [128.0])
    assert p.push_z == push
    assert 0.2 < p.push_z < h  # above a brim, below the top
    assert any("Short part" in n for n in p.notes) == (h < 5)


def test_shortest_object_sets_the_push_height():
    assert eject.plan(text("50.00,1.40"), box(50), [128.0]).push_z == 0.7


def test_too_short_is_refused():
    with pytest.raises(eject.EjectError, match="too short"):
        eject.plan(text("0.80"), box(0.8), [128.0])


def test_brim_cools_longer_and_is_mentioned():
    plain, brim = (eject.plan(text(), box(20, feature=f), [128.0]) for f in ("Outer wall", "Brim"))
    assert not plain.brim and brim.brim
    assert brim.cool_min > plain.cool_min
    assert any("brim" in n for n in brim.notes)


@pytest.mark.parametrize("over, why", [
    ({"printer_model": "Bambu Lab P1S"}, "P1S"),
    ({"curr_bed_type": "Cool Plate"}, "Cool Plate"),
    ({"filament_type": "PLA;TPU"}, "TPU"),
])
def test_refusals(over, why):
    with pytest.raises(eject.EjectError, match=why):
        eject.plan(text(**over), box(20), [128.0])


def test_too_tall_is_refused():
    with pytest.raises(eject.EjectError, match="lift over"):
        eject.plan(text("250.00"), box(250), [128.0])


def test_lanes_start_in_the_middle_and_cover_the_part():
    p = eject.plan(text("3.00"), box(3, x=(60, 190)), [125.0])
    assert p.first_lanes == [125.0]
    assert min(p.sweep_lanes) <= 61 and max(p.sweep_lanes) >= 189
    assert max(b - a for a, b in zip(p.sweep_lanes, p.sweep_lanes[1:])) <= 6


def test_dry_run_never_goes_near_the_part():
    b = eject.block(eject.plan(text(), box(20), [128.0], dry_run=True))
    assert min(z for _, _, z in moves(b)) >= 28


def test_cools_with_heaters_off_before_pushing_and_restores_the_motors():
    p = eject.plan(text(), box(20), [128.0])
    b = eject.block(p)
    first_push = b.index(eject.PUSH_CURRENTS)
    assert b.index("M140 S0") < b.index("M104 S0") < b.index("M400 S60") < first_push
    assert b[:first_push].count("M400 S60") == p.cool_min == 20
    assert b.rindex(eject.CURRENTS) > b.rindex(eject.PUSH_CURRENTS)
    assert b.rindex("G28 X") > b.rindex("push to the front")


def test_progress_stays_below_100_until_the_end():
    b = eject.block(eject.plan(text(), box(20), [128.0]))
    assert set(re.findall(r"M73 P(\d+)", b)) == {"99"}
    left = [int(r) for r in re.findall(r"M73 P99 R(\d+)", b)]
    assert left == sorted(left, reverse=True) and left[-1] >= 1


# ---------------------------------------------------------------- where it goes


def test_inserted_once_at_the_end_of_the_real_end_gcode():
    src = (FIX / "cube.gcode").read_text(encoding="utf-8")
    out = eject.insert(src, "EJECT\n")
    assert out.replace("EJECT\n", "") == src
    after = out[out.index("\nEJECT\n") + 7:]
    assert after.startswith("M18 X Y Z") and "M73 P100" in after
    assert not re.search(r"^(G0|G1|M104 S[1-9]|M140 S[1-9])", after, re.M)


def test_unknown_end_gcode_and_second_eject_are_refused():
    with pytest.raises(eject.EjectError, match="stock A1"):
        eject.insert("; MACHINE_END_GCODE_START\nM400\n", "x")
    with pytest.raises(eject.EjectError, match="already"):
        eject.insert(eject.MARK_START, "x")


# ---------------------------------------------------------------- while printing


def status(**k):
    return SimpleNamespace(**{"in_print": True, "layer": 100, "total_layers": 100, "nozzle_target": 0, "percent": 99, **k})


def test_eject_phase_is_recognised():
    on = {"added": True}
    assert eject.ejecting(status(), on)
    assert not eject.ejecting(status(layer=40, percent=40, nozzle_target=220), on)
    assert not eject.ejecting(status(in_print=False, percent=100), on)
    assert not eject.ejecting(status(), {"added": False}) and not eject.ejecting(status(), None)


def test_bed_guard_leaves_the_cooling_bed_alone():
    from bambu_mcp.bedguard import Guard

    g = Guard()
    s = dict(job="j", bed=60.0, total_layers=100, in_print=True)
    g.observe(SimpleNamespace(**s, layer=50, stage="Printing", bed_target=65, nozzle_target=220), False, 0)
    for t in range(1, 40):
        a = g.observe(SimpleNamespace(**s, layer=100, stage="Printing", bed_target=0, nozzle_target=0), False, t * 60)
        assert a.kind == "none"


def test_studio_copy_check(tmp_path):
    d = tmp_path / "bamboo_model" / "Mon" / "10_42_45#77#53" / "Metadata"
    d.mkdir(parents=True)
    assert eject.in_studio_copy(77, tmp_path) is None
    (d / "plate_1.gcode").write_text("x" * 300_000 + eject.MARK_END + "\nM18\n")
    assert eject.in_studio_copy(77, tmp_path) is True
    assert eject.in_studio_copy(78, tmp_path) is None
    (d / ".77.0.gcode").write_text("sliced again in Studio")
    assert eject.in_studio_copy(77, tmp_path) is False


# ---------------------------------------------------------------- real slices (Studio's headless slicer)


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    return tmp_path


def in_3mf(r):
    with zipfile.ZipFile(r.three_mf) as z:
        assert z.testzip() is None
        return z.read("Metadata/plate_1.gcode"), z.read("Metadata/plate_1.gcode.md5").decode()


@studio
def test_added_when_asked_for(jobs):
    r = slicing.slice_model(slicing.SliceRequest(models=[FIX / "cube.stl"], eject="on"))
    data, md5 = in_3mf(r)
    assert r.eject["added"] and data.count(eject.MARK_START.encode()) == 1
    assert data == r.gcode.read_bytes() and md5 == hashlib.md5(data).hexdigest().upper()
    assert r.confirm_token == hashlib.sha256(r.three_mf.read_bytes()).hexdigest()[:16]
    saved = json.loads((r.job_dir / "job.json").read_text())
    assert saved["eject"]["added"] and "push the part off" in saved["time_note"]


@studio
def test_off_unless_asked_for(jobs):
    r = slicing.slice_model(slicing.SliceRequest(models=[FIX / "cube.stl"]))
    assert r.eject["added"] is False and eject.MARK_START.encode() not in in_3mf(r)[0]


@studio
def test_deep_part_is_moved_forward_and_sliced_again(jobs):
    stl = jobs / "deep.stl"
    trimesh.creation.box(extents=(30, 130, 12)).export(stl)
    r = slicing.slice_model(slicing.SliceRequest(models=[stl], orient="as_is", eject="on"))
    assert r.eject["added"] and r.eject["moved_forward_mm"] > 0
    data, _ = in_3mf(r)
    with zipfile.ZipFile(r.three_mf) as z:
        back = json.loads(z.read("Metadata/plate_1.json"))["bbox_all"][3]
    assert back + 73 <= 254 and data == r.gcode.read_bytes()
    assert r.layers == 60


@studio
def test_thin_part_still_slices_without_it(jobs):
    stl = jobs / "thin.stl"
    trimesh.creation.box(extents=(30, 30, 0.6)).export(stl)
    r = slicing.slice_model(slicing.SliceRequest(models=[stl], orient="as_is", eject="on"))
    assert r.eject["added"] is False and "too short" in r.eject["why"]
