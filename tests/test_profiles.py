import pytest

from bambu_mcp import profiles

pytestmark = pytest.mark.skipif(
    not profiles.config.PROFILES_DIR.exists(), reason="Bambu Studio profiles not installed"
)


def test_filament_density_resolved():
    f = profiles.resolve("filament", "Bambu PLA Basic @BBL A1")
    assert f["filament_density"] == ["1.26"]


def test_machine_start_gcode_from_include():
    m = profiles.resolve("machine", "Bambu Lab A1 0.4 nozzle")
    assert len(m["machine_start_gcode"]) > 100


def test_no_inherits_or_include_left():
    for kind, name in [
        ("machine", "Bambu Lab A1 0.4 nozzle"),
        ("process", "0.20mm Standard @BBL A1"),
        ("filament", "Bambu PETG HF @BBL A1"),
    ]:
        d = profiles.resolve(kind, name)
        assert "inherits" not in d and "include" not in d


def test_list_presets_compatible():
    names = profiles.list_presets("process", "Bambu Lab A1 0.4 nozzle")
    assert "0.20mm Standard @BBL A1" in names
    assert not any("X1C" in n for n in names)


def test_unknown_preset_suggests():
    with pytest.raises(profiles.UnknownPreset) as e:
        profiles.resolve("process", "0.2mm standard A1")
    assert "0.20mm Standard @BBL A1" in e.value.suggestions


def test_write_flat_applies_overrides(tmp_path):
    p = profiles.write_flat("process", "0.20mm Standard @BBL A1", {"brim_width": "8"}, tmp_path / "p.json")
    import json

    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["brim_width"] == "8"
    assert d["from"] == "system"
    assert d["name"] == "0.20mm Standard @BBL A1"
