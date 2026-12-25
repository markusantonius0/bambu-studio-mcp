from pathlib import Path
import shutil

import pytest
import trimesh

from bambu_mcp import config
from bambu_mcp.slicing import SliceError, SliceRequest, read_config_value, slice_model, validate_overrides

FIX = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
studio = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")


@pytest.fixture(autouse=True)
def jobs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")


@pytest.fixture
def cube_in_spaced_dir(tmp_path):
    d = tmp_path / "my models"
    d.mkdir()
    return shutil.copy(FIX / "cube.stl", d / "cube 20mm.stl")


def test_validate_overrides_rejects_unknown_and_bad_numbers():
    flat = {"brim_width": "5", "wall_loops": "2", "nozzle_temperature": ["220"]}
    with pytest.raises(ValueError, match="nope_key"):
        validate_overrides({"nope_key": 1}, flat)
    with pytest.raises(ValueError, match="brim_width"):
        validate_overrides({"brim_width": "abc"}, flat)
    assert validate_overrides({"nozzle_temperature": 230, "wall_loops": 3}, flat) == {
        "nozzle_temperature": ["230"],
        "wall_loops": "3",
    }


@studio
def test_slice_cube_in_path_with_spaces(cube_in_spaced_dir):
    r = slice_model(SliceRequest(models=[cube_in_spaced_dir]))
    assert r.layers == 100
    assert 0 < r.filament_g[0] < 20
    assert r.three_mf.exists() and r.thumbnail and r.thumbnail.exists()
    assert len(r.confirm_token) == 16
    assert read_config_value(r.gcode, "curr_bed_type") == "Textured PEI Plate"


@studio
def test_sliced_3mf_has_valid_model_settings():
    import xml.dom.minidom
    import zipfile

    r = slice_model(SliceRequest(models=[FIX / "cube.stl"]))
    with zipfile.ZipFile(r.three_mf) as z:
        xml.dom.minidom.parseString(z.read("Metadata/model_settings.config"))
        assert "Metadata/plate_1.gcode" in z.namelist()


@studio
def test_brim_and_support_overrides_reach_gcode():
    r = slice_model(
        SliceRequest(
            models=[FIX / "cube.stl"],
            overrides={"brim_type": "outer_only", "brim_width": 8, "enable_support": True, "support_type": "tree(auto)"},
        )
    )
    assert read_config_value(r.gcode, "brim_width") == "8"
    assert read_config_value(r.gcode, "enable_support") == "1"


@studio
def test_bad_override_rejected_before_slicing():
    with pytest.raises(ValueError):
        slice_model(SliceRequest(models=[FIX / "cube.stl"], overrides={"nope_key": 1}))
    assert not list(config.JOBS_DIR.glob("*")) if config.JOBS_DIR.exists() else True


@studio
def test_too_big_model_reports_studio_error(tmp_path):
    big = tmp_path / "big.stl"
    trimesh.creation.box(extents=(300, 300, 300)).export(big)
    with pytest.raises(SliceError) as e:
        slice_model(SliceRequest(models=[big]))
    assert e.value.studio_message


@studio
def test_explicit_rotation(tmp_path):
    box = tmp_path / "box.stl"
    m = trimesh.creation.box(extents=(10, 20, 30))
    m.export(box)
    r = slice_model(SliceRequest(models=[box], orient=(90, 0, 0)))
    assert r.max_z == pytest.approx(20, abs=0.3)
