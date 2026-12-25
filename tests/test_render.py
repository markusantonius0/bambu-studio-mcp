from pathlib import Path
import numpy as np
import pytest

from bambu_mcp import config
from bambu_mcp.camera import Camera, look_at, solve_pose
from bambu_mcp.gcode import Layer, Toolpaths, parse_gcode
from bambu_mcp.render import render_expected, side_by_side

GCODE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "cube.gcode"


@pytest.fixture(scope="module")
def tp():
    return parse_gcode(GCODE)


def test_parse_layers(tp):
    assert len(tp.layers) == 100
    assert tp.layers[0].z == pytest.approx(0.2)
    pts = np.concatenate([L.segments.reshape(-1, 3) for L in tp.layers])
    span = pts.max(0) - pts.min(0)
    assert span[0] == pytest.approx(20, abs=0.6) and span[1] == pytest.approx(20, abs=0.6)


def test_no_purge_or_custom_segments(tp):
    assert all("Custom" not in L.features for L in tp.layers)
    pts = np.concatenate([L.segments.reshape(-1, 3) for L in tp.layers])
    # The A1 purge line runs along the front edge (y < 5); it must not be included
    assert pts[:, 1].min() > 50


def test_solve_pose_round_trip():
    truth = look_at(eye=(-40, -60, 260), target=(128, 128, 20), size=(1280, 720))
    world = np.array(
        [[0, 0, 0], [256, 0, 0], [256, 256, 0], [0, 256, 0], [128, 128, 0], [64, 200, 0], [200, 64, 30], [128, 128, 60]],
        float,
    )
    img, _ = truth.project(world)
    cam, rms = solve_pose(img.tolist(), world.tolist(), (1280, 720), bed_ref_y=128)
    assert rms < 0.5


def test_bed_motion_shifts_projection():
    cam = look_at(eye=(-40, -60, 260), target=(128, 128, 20), bed_ref_y=128)
    p = np.array([[128, 128, 0]], float)
    a, _ = cam.project(p, bed_y=128)
    b, _ = cam.project(p, bed_y=28)
    assert np.linalg.norm(a - b) > 20


def test_render_draws_inside_bed(tp):
    cam = look_at(eye=(-40, -60, 260), target=(128, 128, 20), size=(640, 360))
    img = render_expected(tp, 50, cam)
    blank = render_expected(Toolpaths(), 0, cam)
    assert img.shape == (360, 640, 3)
    assert (img != blank).any()


def test_empty_layer_renders():
    tp = Toolpaths([Layer(0, 0.2, np.zeros((0, 2, 3), np.float32), [], 128.0)])
    cam = look_at(eye=(-40, -60, 260), target=(128, 128, 20), size=(320, 180))
    assert render_expected(tp, 0, cam).shape == (180, 320, 3)


def test_side_by_side_heights_match(tp):
    cam = look_at(eye=(-40, -60, 260), target=(128, 128, 20), size=(640, 360))
    live = np.zeros((720, 1280, 3), np.uint8)
    out = side_by_side(live, render_expected(tp, 10, cam))
    assert out.shape[0] == 720
