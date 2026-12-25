from pathlib import Path
import pytest
import trimesh

from bambu_mcp.analysis import analyze_model
from bambu_mcp import config

FIX = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def test_cube_has_no_overhangs():
    r = analyze_model(FIX / "cube.stl")
    assert r["bbox_mm"] == [20, 20, 20]
    for c in r["candidates"]:
        assert c["overhang_mm2"] == 0
        assert c["bed_contact_mm2"] == pytest.approx(400, abs=1)


def test_l_bracket_orientation_matters(tmp_path):
    # An upside-down L: a horizontal arm sticking out at the top
    post = trimesh.creation.box(extents=(10, 10, 40))
    post.apply_translation((5, 5, 20))
    arm = trimesh.creation.box(extents=(30, 10, 10))
    arm.apply_translation((25, 5, 35))
    path = tmp_path / "l.stl"
    trimesh.util.concatenate([post, arm]).export(path)
    r = analyze_model(path)
    overhangs = [c["overhang_mm2"] for c in r["candidates"]]
    assert max(overhangs) > 0
    assert min(overhangs) == 0
    assert r["candidates"][0]["overhang_mm2"] == 0  # best first


def test_too_big_flagged(tmp_path):
    path = tmp_path / "big.stl"
    trimesh.creation.box(extents=(300, 20, 20)).export(path)
    r = analyze_model(path)
    assert not any(c["fits_bed"] for c in r["candidates"] if c["footprint_mm"][0] > 256 or c["footprint_mm"][1] > 256)
