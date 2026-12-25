"""The camera calibration sheet, and fitting the camera from clicks."""

from pathlib import Path

import numpy as np
import pytest

from bambu_mcp import calibration as cal
from bambu_mcp import camera, config, printers
from bambu_mcp.gcode import Layer, Toolpaths, parse_gcode

studio = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")
SIZE = (1280, 720)


def sheet(bed, shift=(0.0, 0.0), end=(180.0, 98.4)):
    """Toolpaths of a sheet, as if sliced and moved by `shift`."""
    segs = []
    for x0, y0, x1, y1 in cal.bars(bed):
        c = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        segs += [((*a, 0.2), (*b, 0.2)) for a, b in zip(c, c[1:])]
    a = np.array(segs, np.float32)
    a[..., 0] += shift[0]
    a[..., 1] += shift[1]
    f = ["Outer wall"] * len(a)
    return Toolpaths([Layer(0, 0.2, a, f, 0), Layer(1, 0.4, a, f, 0)], *end)


def test_marks_follow_a_shift_and_refuse_a_wrong_size():
    bed = (256.0, 256.0)
    marks = cal.sheet_marks(sheet(bed, (3, -2)), bed)
    assert np.allclose(np.array(marks)[:, :2], np.array(cal.layout(bed)) + [3, -2], atol=0.01)
    with pytest.raises(cal.CalibrationError, match="measures"):
        cal.sheet_marks(sheet((180.0, 180.0)), bed)


# A camera on the gantry at the front left (A1), one inside a closed printer at the front left top (X1), a big bed (H2D)
CAMERAS = [
    ("Bambu Lab A1", (-40, -60, 190), 85, -0.25),
    ("Bambu Lab X1 Carbon", (10, 15, 230), 95, -0.3),
    ("Bambu Lab H2D", (330, 10, 260), 100, -0.2),
    ("Bambu Lab A1 mini", (-30, -60, 190), 80, -0.1),
]


def view(model, eye, fov, k1, noise=0.0, seed=0):
    m = printers.model(model)
    w, d = m.bed_mm
    tp = sheet(m.bed_mm)
    truth = camera.look_at(eye=eye, target=(w / 2, d / 2, -20), size=SIZE, fov_deg=fov, bed_ref_y=tp.end_y)
    truth.dist[0], truth.ref_z, truth.moves_y = k1, tp.end_z, m.bed_moves_y
    px, _ = truth.project(np.array(cal.sheet_marks(tp, m.bed_mm)))
    return m, tp, truth, px + np.random.default_rng(seed).normal(0, noise, px.shape)


@studio
@pytest.mark.parametrize("model,eye,fov,k1", CAMERAS)
def test_fit_from_careful_clicks(choose, model, eye, fov, k1):
    choose(model)
    for seed in range(5):
        m, tp, truth, px = view(model, eye, fov, k1, noise=1.0, seed=seed)
        f = cal.fit([tuple(p) for p in px], SIZE, tp)
        assert f.good and f.rms < 3
        # what matters: a part elsewhere on the bed, at another height, lands in the right place
        w, d = m.bed_mm
        part = np.array([[w * 0.5, d * 0.5, 30], [w * 0.4, d * 0.6, 5], [w * 0.6, d * 0.45, 15]])
        a, _ = truth.project(part, bed_y=d * 0.5, nozzle_z=30)
        b, _ = f.cam.project(part, bed_y=d * 0.5, nozzle_z=30)
        seen = ((a >= 0) & (a <= SIZE)).all(1)
        assert seen.any() and np.linalg.norm(a - b, axis=1)[seen].max() < 25


@studio
@pytest.mark.parametrize("model,eye,fov,k1", CAMERAS[:2])
def test_wrong_clicks_are_noticed(choose, model, eye, fov, k1):
    choose(model)
    _, tp, _, px = view(model, eye, fov, k1)
    mirrored = px.reshape(3, 3, 2)[:, ::-1].reshape(-1, 2)
    swapped = px.copy()
    swapped[[0, 4]] = swapped[[4, 0]]
    for bad in (mirrored, swapped):
        try:
            assert not cal.fit([tuple(p) for p in bad], SIZE, tp).good
        except cal.CalibrationError:
            pass
    one_off = px.copy()
    one_off[6] += [60, 0]
    f = cal.fit([tuple(p) for p in one_off], SIZE, tp)
    assert not f.good


@studio
def test_bed_moves_up_and_down_only(choose):
    choose("Bambu Lab X1 Carbon")
    _, tp, _, px = view(*CAMERAS[1])
    cam = cal.fit([tuple(p) for p in px], SIZE, tp).cam
    p = np.array([[128.0, 128.0, 10.0]])
    assert np.allclose(cam.project(p, bed_y=10)[0], cam.project(p, bed_y=200)[0])
    assert not np.allclose(cam.project(p, nozzle_z=10)[0], cam.project(p, nozzle_z=60)[0])


def test_end_position_counts_every_kind_of_move(tmp_path):
    g = tmp_path / "a.gcode"
    g.write_text("; CHANGE_LAYER\n; Z_HEIGHT: 0.2\nG90\nG1 X1 Y5 Z0.2\nG1 Y275.5 F9000\nG380 S2 Z135.4 F900 P15000\nG91\nG380 S2 Z2 F900\nG90\nM18\n")
    tp = parse_gcode(g)
    assert (tp.end_y, round(tp.end_z, 1)) == (275.5, 137.4)


@studio
def test_corners_are_marked_approximate_and_saved(choose, tmp_path):
    choose("Bambu Lab A1")
    _, tp, truth, _ = view(*CAMERAS[0])
    px, _ = truth.project(np.array([[0, 0, 0], [256, 0, 0], [256, 256, 0], [0, 256, 0]], float))
    if not ((px >= 0).all() and (px <= SIZE).all()):
        px = np.clip(px, 0, SIZE)
    f = cal.fit_corners([tuple(p) for p in px], SIZE, tp)
    cam = camera.Camera.load(f.cam.save(tmp_path / "c.json"))
    assert cam.approximate and cam.moves_y and cam.printer == "Bambu Lab A1"


@studio
def test_calibration_of_another_printer_isnt_used(choose):
    choose("Bambu Lab A1")
    _, tp, _, px = view(*CAMERAS[0])
    cal.fit([tuple(p) for p in px], SIZE, tp).cam.save()
    assert camera.current_camera().calibrated
    choose("Bambu Lab P1S")
    assert not camera.current_camera().calibrated
    config.CALIBRATION_FILE.unlink()


@studio
@pytest.mark.parametrize("model,nozzle", [("Bambu Lab A1", "0.4"), ("Bambu Lab A1 mini", "0.2"), ("Bambu Lab X1 Carbon", "0.8"), ("Bambu Lab H2D", "0.4")])
def test_real_slice(choose, model, nozzle, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)
    choose(model, nozzle)
    r = cal.slice_sheet()
    tp = parse_gcode(r.gcode)
    marks = np.array(cal.sheet_marks(tp, printers.current().bed_mm))
    w, d = printers.current().bed_mm
    assert (marks[:, 0] > 20).all() and (marks[:, 0] < w - 20).all() and (marks[:, 1] > 20).all() and (marks[:, 1] < d - 20).all()
    assert sum(r.filament_g) < 12 and 0.3 < r.max_z < 0.6
    assert tp.end_z > 50  # printers park well away from the part
    print(model, nozzle, round(sum(r.filament_g), 1), "g", round(r.time_s / 60), "min", tp.end_y, tp.end_z, marks[4])
