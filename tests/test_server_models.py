"""The server set up for other printers, and a slice through the real connection."""

import json
from pathlib import Path

import pytest

from bambu_mcp import config
from mcp_client import everything

studio = pytest.mark.skipif(not config.STUDIO_EXE.exists(), reason="Bambu Studio not installed")
CUBE = str(Path(__file__).parent / "fixtures" / "cube.stl")


@studio
@pytest.mark.parametrize("model,says,never", [
    ("Bambu Lab X1 Carbon", ("enclosed", "the bed moves up and down", "open the door"), ("Auto-eject", "shakes the part", "This printer is open")),
    ("Bambu Lab H2D", ("It has 2 nozzles", "nozzle 350", "bed 120"), ("Auto-eject", "shakes the part")),
    ("Bambu Lab A1 mini", ("180 x 180 x 180", "shakes the part", "bed 80"), ("Auto-eject", "open the door")),
])
def test_other_printers(start, choose, model, says, never):
    choose(model, features={"auto_eject": True, "bed_guard": True})  # A1 extras left on from before
    _, text = everything(start())
    for x in (model, *says):
        assert x in text, x
    for x in (*never, "Bambu Lab A1 (", "@BBL A1 ", "{{", "<!--"):
        assert x not in text, x


@studio
def test_slice_render_and_look_up(start):
    c = start()
    r, text = c.tool("slice_model", models=[CUBE], overrides={"brim_type": "outer_only"})
    summary = json.loads(r["content"][0]["text"])
    assert summary["layers"] == 100 and "eject" not in summary and any(x["type"] == "image" for x in r["content"])
    r, _ = c.tool("render_expected_view", job=summary["job_dir"], layer=50)
    assert any(x["type"] == "image" for x in r["content"])
    assert "brim_width" in c.tool("lookup_setting", query="brim")[1]
    # never sent: no plate check, then a made-up one
    job, token = Path(summary["job_dir"]).name, summary["confirm_token"]
    assert "check_build_plate" in c.tool("send_print", job=job, confirm_token=token)[1]
    assert "check_build_plate" in c.tool("send_print", job=job, confirm_token=token, plate_check="made-up")[1]
    assert "ticked" in c.tool("send_print", job=job, confirm_token=token, plate_check="user")[1]
