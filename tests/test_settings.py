import json

import pytest

from bambu_mcp import config, settings


def test_follows_the_file_without_a_restart(choose):
    assert config.DEFAULT_MACHINE == "Bambu Lab A1 0.4 nozzle" and config.BED_SIZE_MM == (256, 256)
    choose("Bambu Lab A1 mini", "0.2")
    assert config.DEFAULT_MACHINE == "Bambu Lab A1 mini 0.2 nozzle" and config.BED_SIZE_MM == (180, 180)


def test_save_merges_and_keeps_unknown_keys():
    settings.save({"later_version": {"x": 1}})
    settings.save({"checks": {"temps": True}})
    s = settings.load()
    assert s["later_version"] == {"x": 1} and s["checks"] == {"status": False, "temps": True, "camera": False, "send": False}


def test_broken_file_is_reported_then_put_aside():
    settings.path().write_text("{half", encoding="utf-8")
    with pytest.raises(settings.SettingsBroken):
        settings.load()
    aside = settings.repair()
    assert aside.read_text(encoding="utf-8") == "{half" and settings.load()["printer"]["model"] == ""


def test_byte_order_mark_is_fine():
    settings.path().write_bytes(b"\xef\xbb\xbf" + json.dumps({"collection_name": "José"}).encode())
    assert settings.load()["collection_name"] == "José"


def test_nothing_is_on_by_default():
    settings.path().unlink()
    s = settings.load()
    assert not any(s["features"].values()) and not any(s["checks"].values())
    with pytest.raises(settings.SetupNeeded, match="Setup and calibration"):
        settings.require_check("send")
    with pytest.raises(settings.SetupNeeded):
        config.DEFAULT_MACHINE  # noqa: B018


def test_a1_extras_never_on_for_other_printers(choose):
    settings.save({"features": {"auto_eject": True, "bed_guard": True, "plug": True}})
    assert settings.feature("auto_eject") and settings.feature("bed_guard")
    choose("Bambu Lab A1 mini")
    assert not settings.feature("auto_eject") and not settings.feature("bed_guard") and settings.feature("plug")
