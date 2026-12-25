"""What the website needs to know about the printer, as JSON on stdout. python -m bambu_mcp.info"""

from __future__ import annotations

import json
import sys


def info() -> dict:
    from . import printers, settings

    m = printers.current()
    s = settings.load()
    return {"model": m.as_dict(), "nozzle": s["printer"]["nozzle"], "presets": printers.chosen_presets(), "checks": s["checks"],
            "plug": s["features"]["plug"], "collection": s["collection_name"] if s["features"]["collection"] else ""}


if __name__ == "__main__":
    try:
        out = info()
    except Exception as e:  # noqa: BLE001 - shown on the website
        out = {"error": str(e)}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
