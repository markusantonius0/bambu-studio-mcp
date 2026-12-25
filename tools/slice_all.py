"""Slice a cube and the calibration sheet for every printer model and nozzle size. Nothing is sent.

python tools/slice_all.py
"""

import os
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

CUBE = Path(__file__).resolve().parents[1] / "tests/fixtures/cube.stl"


def one(job):
    model, nozzle, home = job
    os.environ.update(BAMBU_MCP_HOME=str(Path(home) / f"{model} {nozzle}"), BAMBU_MCP_NO_STUDIO="1")
    from bambu_mcp import calibration, config, printers, settings, slicing
    from bambu_mcp.gcode import parse_gcode

    config.JOBS_DIR, config.DATA_DIR = settings.home() / "jobs", settings.data_dir()
    settings.save({"printer": {"model": model, "nozzle": nozzle}})
    try:
        r = slicing.slice_model(slicing.SliceRequest(models=[CUBE]))
        s = calibration.slice_sheet()
        end = parse_gcode(s.gcode)
        m = printers.current()
        assert r.layers > 20 and r.settings_used["machine"] == m.machine(nozzle)
        return True, f"{model} {nozzle}: cube {r.layers} layers, sheet {sum(s.filament_g):.1f} g {round(s.time_s / 60)} min, parks at y {end.end_y:.0f} z {end.end_z:.0f}{' ' + str(r.warnings + s.warnings) if r.warnings + s.warnings else ''}"
    except Exception as e:  # noqa: BLE001 - listed at the end
        return False, f"{model} {nozzle}: {type(e).__name__} {str(e)[:300]}"


if __name__ == "__main__":
    from bambu_mcp import printers

    t = time.time()
    with tempfile.TemporaryDirectory() as home, ProcessPoolExecutor(5) as ex:
        res = list(ex.map(one, [(m.name, n, home) for m in printers.models() for n in m.nozzle_sizes]))
    for ok, text in res:
        print("ok  " if ok else "FAIL", text)
    print(f"{sum(ok for ok, _ in res)} of {len(res)} fine, {time.time() - t:.0f} s")
    sys.exit(not all(ok for ok, _ in res))
