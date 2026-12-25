"""Install the Setup program into a throwaway profile, use every part, reinstall, uninstall.

python tools/install_test.py [keep]     Never touches the real user's settings or AI apps, never opens Bambu Studio's window.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "dist/BambuStudioMCP-Setup.exe"
TOP = Path(tempfile.mkdtemp(prefix="bsm install "))
HOME = TOP / "José Núñez"
APP = HOME / "AppData/Local/Programs/Bambu Studio MCP"
DATA = HOME / "Bambu Studio MCP"
for d in ("AppData/Roaming/Claude", "AppData/Local/Temp", ".cursor", ".codex"):
    (HOME / d).mkdir(parents=True)
(HOME / ".cursor/mcp.json").write_text('{"mcpServers": {"other": {"command": "x"}}}')
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "BAMBU_MCP", "VIRTUAL_ENV"))},
       "USERPROFILE": str(HOME), "APPDATA": str(HOME / "AppData/Roaming"), "LOCALAPPDATA": str(HOME / "AppData/Local"),
       "BAMBU_MCP_STARTUP_DIR": str(HOME / "startup"), "BAMBU_MCP_NO_STUDIO": "1", "PATH": os.environ["SystemRoot"] + r"\System32"}
PY = APP / "python/python.exe"
t0 = time.time()


def say(text):
    print(f"{time.time() - t0:5.0f} s  {text}", flush=True)


def py(code, *a, **k):
    r = subprocess.run([str(PY), "-I", "-c", code, *a], env=ENV, capture_output=True, text=True, encoding="utf-8", cwd=TOP, **k)
    assert r.returncode == 0, r.stderr[-1500:]
    return r.stdout.strip()


def install():
    r = subprocess.run([str(SETUP), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={APP}", "/TASKS=website", f"/LOG={TOP / 'install.log'}"], env=ENV)
    assert r.returncode == 0 and PY.exists(), r.returncode


def files():
    return {str(f.relative_to(APP)): f.stat().st_mtime_ns for f in APP.rglob("*") if f.is_file()}


class Server:
    def __init__(self):
        self.p = subprocess.Popen([str(PY), "-I", "-m", "bambu_mcp.server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, encoding="utf-8", cwd=TOP)
        self.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "1"})

    def ask(self, method, **params):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        while True:
            m = json.loads(self.p.stdout.readline())
            if m.get("id") == 1:
                return m["result"]

    def tool(self, name, **a):
        return self.ask("tools/call", name=name, arguments=a)


try:
    install()
    say(f"installed, {sum(f.stat().st_size for f in APP.rglob('*') if f.is_file()) / 1e6:.0f} MB")
    before = files()
    py("from bambu_mcp import settings; settings.save({'printer': {'model': 'Bambu Lab P1S', 'nozzle': '0.4'}})")
    assert (DATA / "data/settings.json").exists()
    model = HOME / "Módel würfel.stl"
    shutil.copy(ROOT / "tests/fixtures/cube.stl", model)
    s = Server()
    r = s.tool("slice_model", models=[str(model)])
    d = json.loads(r["content"][0]["text"])
    assert d.get("layers") == 100 and "José" in d["job_dir"] and any(c["type"] == "image" for c in r["content"]), d
    r = s.tool("render_expected_view", job=d["job_dir"], layer=50)
    assert any(c["type"] == "image" for c in r["content"]), r
    say("the server slices and draws from a folder with accents")
    py("from bambu_mcp import calibration, imgio, config; import numpy as np; calibration.slice_sheet(); p=imgio.write(config.DATA_DIR/'ä.png', np.zeros((9,9,3),np.uint8)); assert imgio.read(p) is not None")
    say("the calibration sheet and pictures work there")
    py("from bambu_mcp.setup import apps; [apps.add(a) for a in ('claude-desktop','cursor','codex')]; assert all(apps.is_added(apps.app(a)) for a in ('claude-desktop','cursor','codex'))")
    cmd = json.loads((HOME / ".cursor/mcp.json").read_text(encoding="utf-8"))["mcpServers"]["bambu-studio"]
    p = subprocess.run([cmd["command"], *cmd["args"]], input='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}\n', env=ENV, capture_output=True, encoding="utf-8", timeout=60)
    assert "bambu-studio" in p.stdout, p.stderr[-800:]
    say("AI app entries work as written")
    py("from bambu_mcp.setup import extras; extras.SITE_PORT=8147; extras.set_website(password='correct horse battery', startup=True); extras.start_website()")
    req = urllib.request.Request("http://localhost:8147/api/login", data=b'{"password":"correct horse battery"}', headers={"Origin": "http://localhost:8147"})
    with urllib.request.urlopen(req) as a:
        cookie = a.headers["Set-Cookie"].split(";")[0]
    with urllib.request.urlopen(urllib.request.Request("http://localhost:8147/api/state", headers={"Cookie": cookie})) as a:
        st = json.loads(a.read())
    assert st["printer"]["model"]["name"] == "Bambu Lab P1S", st["printer"]
    with urllib.request.urlopen(urllib.request.Request("http://localhost:8147/api/jobs", headers={"Cookie": cookie})) as a:
        assert len(json.loads(a.read())["jobs"]) == 2
    say("the website starts, signs in, and sees the printer and jobs")
    changed = {k for k, v in files().items() if before.get(k) != v}
    assert not changed, f"written into the program folder: {sorted(changed)[:5]}"
    install()
    assert s.p.wait(5) is not None and (DATA / "data/settings.json").exists()
    s = Server()
    assert json.loads(s.tool("list_jobs")["content"][0]["text"])
    say("installing again over a running copy works and keeps the settings")
    un = next(APP.glob("unins*.exe"))
    subprocess.run([str(un), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], env=ENV)
    for _ in range(60):
        if not PY.exists() and not list(APP.glob("unins*.exe")):
            break
        time.sleep(0.5)
    left = [str(f.relative_to(APP)) for f in APP.rglob("*")] if APP.exists() else []
    assert not left, left[:10]
    assert json.loads((HOME / ".cursor/mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {"other": {"command": "x"}}}
    assert "bambu-studio" not in (HOME / ".codex/config.toml").read_text(encoding="utf-8")
    assert not list((HOME / "startup").glob("*.lnk")) and (DATA / "jobs").exists()
    say("uninstalled: nothing left in the program folder, AI apps restored, jobs kept")
finally:
    subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Process | ? { $_.Path -and $_.Path.StartsWith($env:BSM_TOP, 'OrdinalIgnoreCase') } | Stop-Process -Force"], env={**os.environ, "BSM_TOP": str(TOP)})
    if "keep" not in sys.argv:
        shutil.rmtree(TOP, ignore_errors=True)
print("all fine")
