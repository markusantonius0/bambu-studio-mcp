import pytest

from bambu_mcp import config, printers, profiles

pytestmark = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")


def test_known_models():
    m = {x.short: x for x in printers.models()}
    assert len(m) >= 16
    a1 = m["A1"]
    assert (a1.arch, a1.enclosed, a1.nozzles, a1.bed_mm, a1.height_mm) == ("i3", False, 1, (256, 256), 256)
    assert (a1.nozzle_max, a1.bed_max) == (300, 100) and "motor noise cancellation" in a1.calibrations
    x1c = m["X1 Carbon"]
    assert (x1c.arch, x1c.enclosed, x1c.nozzles, x1c.bed_moves_y) == ("core_xy", True, 1, False)
    h2d = m["H2D"]
    assert (h2d.nozzles, h2d.nozzle_max, h2d.bed_max) == (2, 350, 120) and "nozzle offset calibration" in h2d.calibrations
    assert m["A1 mini"].bed_mm == (180, 180) and m["A1 mini"].bed_max == 80


def test_every_model_and_nozzle_has_working_defaults():
    for m in printers.models():
        assert m.nozzle_sizes and m.plate in config.PLATES, m.name
        for size in m.nozzle_sizes:
            d = printers.defaults(m, size)
            for kind in ("process", "filament"):
                assert d["machine"] in profiles.resolve(kind, d[kind])["compatible_printers"], (m.name, size, kind)


def test_nozzle_count_agrees_with_the_slicer():
    """Temperatures are read by nozzle count, so a disagreement between Studio's files matters."""
    for m in printers.models():
        n = len(profiles.resolve("machine", m.machine("0.4"))["nozzle_diameter"])
        assert m.nozzles == n, (m.name, m.nozzles, n)


def test_preset_lists_only_fit_the_chosen_printer(choose):
    for name in ("Bambu Lab A1", "Bambu Lab H2D", "Bambu Lab X1 Carbon"):
        choose(name)
        for kind in ("process", "filament"):
            got = profiles.list_presets(kind, config.DEFAULT_MACHINE)
            assert len(got) > 5
            assert all(config.DEFAULT_MACHINE in (profiles.resolve(kind, p).get("compatible_printers") or [config.DEFAULT_MACHINE]) for p in got)
