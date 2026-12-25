"""Build the installer: a trimmed Python with every package, the website with Node, and the Setup program.

    python packaging/build.py [--app-only]
"""

from __future__ import annotations

import argparse
import compileall
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD, DIST = ROOT / "build", ROOT / "dist"
APP = BUILD / "app"
ISCC = [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Inno Setup 6/ISCC.exe", Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")]

# Parts of Python nobody needs here
LIB_SKIP = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "venv", "pydoc_data", "site-packages", "__pycache__", "turtle.py"}
DLL_SKIP = ("tcl", "tk", "_tkinter", "_test", "_ctypes_test")
PKG_SKIP = ("pythonwin", "adodbapi", "isapi", "PyWin32.chm", "cv2/opencv_videoio_ffmpeg*", "win32com/demos", "win32com/test", "win32com/HTML", "win32/Demos",
            "win32/test", "win32comext/*/demos", "win32comext/*/test", "bin", "Scripts")


def run(*cmd, **k):
    print(">", " ".join(str(c) for c in cmd)[:150])
    return subprocess.run([str(c) for c in cmd], check=True, **k)


def python() -> None:
    base, to = Path(sys.base_prefix), APP / "python"
    to.mkdir(parents=True)
    for f in base.iterdir():
        if f.suffix.lower() in (".exe", ".dll") or f.name == "LICENSE.txt":
            shutil.copy2(f, to)
    shutil.copytree(base / "DLLs", to / "DLLs", ignore=lambda d, n: [x for x in n if x.lower().startswith(DLL_SKIP)])
    shutil.copytree(base / "Lib", to / "Lib", ignore=lambda d, n: [x for x in n if x == "__pycache__" or (Path(d) == base / "Lib" and x in LIB_SKIP)])
    site = to / "Lib" / "site-packages"
    site.mkdir()
    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv.exe")
    req = BUILD / "requirements.txt"
    run(uv, "export", "--frozen", "--no-dev", "--no-emit-project", "-q", "-o", req, cwd=ROOT)
    run(uv, "pip", "install", "-q", "--require-hashes", "--no-compile", "--python", sys.executable, "--target", site, "-r", req)
    for pat in PKG_SKIP:
        for f in site.glob(pat):
            shutil.rmtree(f) if f.is_dir() else f.unlink()
    for d in ("tests", "comtypes/test"):
        for f in list(site.rglob(d)):
            shutil.rmtree(f, ignore_errors=True)
    for f in [*site.rglob("*.pyi"), *site.rglob("direct_url.json"), *site.glob("*.whl")]:
        f.unlink()
    shutil.copytree(ROOT / "src/bambu_mcp", site / "bambu_mcp", ignore=shutil.ignore_patterns("__pycache__"))
    # Compiled here so nothing is written to the program folder later; without this PC's paths inside.
    from py_compile import PycInvalidationMode

    if not compileall.compile_dir(to / "Lib", quiet=2, stripdir=str(to), workers=0, invalidation_mode=PycInvalidationMode.UNCHECKED_HASH):
        print("  (some files that are only templates weren't compiled)")


def website() -> None:
    to = APP / "website"
    shutil.copytree(ROOT / "website", to, ignore=shutil.ignore_patterns("node_modules", "test", "data"))
    shutil.copy2(ROOT / "website/package-lock.json", to)
    run("cmd", "/c", "npm", "ci", "--omit=dev", "--ignore-scripts", "--no-fund", "--no-audit", "--silent", cwd=to)
    for f in list((to / "node_modules").rglob("*")):
        if f.is_file() and (f.suffix in (".map", ".ts", ".mts", ".cts") or f.name == ".package-lock.json"):
            f.unlink()
    shutil.rmtree(to / "node_modules/@anthropic-ai/sdk/src", ignore_errors=True)
    node = shutil.which("node")
    (APP / "node").mkdir()
    shutil.copy2(node, APP / "node/node.exe")


def licences() -> None:
    to = APP / "licenses"
    shutil.copytree(ROOT / "packaging/licenses", to)
    shutil.copy2(APP / "python/LICENSE.txt", to / "python.txt")
    names = []
    for d in sorted((APP / "python/Lib/site-packages").glob("*.dist-info")):
        name = d.name.removesuffix(".dist-info")
        texts = [f for f in d.rglob("*") if f.is_file() and f.name.lower().startswith(("license", "licence", "copying", "notice"))]
        if texts:
            (to / f"{name}.txt").write_text("\n\n".join(f.read_text(encoding="utf-8", errors="replace") for f in texts), encoding="utf-8")
        names.append(f"{name}{'' if texts else '  (see its page on pypi.org)'}")
    for f in sorted((APP / "website/node_modules").rglob("LICENSE*")):
        shutil.copy2(f, to / f"npm-{'-'.join(f.parent.relative_to(APP / 'website/node_modules').parts).replace('@', '')}.txt")
    (to / "README.txt").write_text("What is included, each under its own licence (in this folder):\n\nPython\nNode.js\n" + "\n".join(names) + "\n", encoding="utf-8")


def guide() -> None:
    import markdown

    html = markdown.markdown((ROOT / "README.md").read_text(encoding="utf-8").split("## From the source")[0], extensions=["tables"])
    css = ("body{font:17px/1.6 'Segoe UI',sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#1c2530;background:#fbfcfd}h1,h2{font-family:Bahnschrift,'Segoe UI',sans-serif;line-height:1.2}"
           "img{max-width:100%;border:1px solid #c5ced8;border-radius:6px}td,th{text-align:left;padding:.4rem .8rem .4rem 0;border-bottom:1px solid #c5ced8;vertical-align:top}code{background:#e8ebef;padding:.1rem .3rem}"
           "@media(prefers-color-scheme:dark){body{color:#e5eaf0;background:#131920}a{color:#a9c6ea}code{background:#25303b}td,th,img{border-color:#35424f}}")
    (APP / "guide.html").write_text(f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Bambu Studio MCP</title><style>{css}</style>{html}</html>", encoding="utf-8")
    shutil.copytree(ROOT / "docs", APP / "docs")


def icon() -> None:
    from PIL import Image

    Image.open(ROOT / "website/public/icon-512.png").save(APP / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 256)])


def check() -> None:
    """The packed Python has to work by itself."""
    py = APP / "python/python.exe"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "VIRTUAL_ENV", "UV_"))}
    run(py, "-I", "-c", "import bambu_mcp.server, bambu_mcp.setup.server, bambu_mcp.bedguard, bambu_mcp.calibration, win32com.client, win32api, sys; "
        "assert all(sys.prefix in p for p in sys.path if p), sys.path; print('  packed Python', sys.version.split()[0], 'works')", env=env, cwd=BUILD)


def installer(version: str) -> Path:
    iscc = next((p for p in ISCC if p.exists()), None) or sys.exit("Inno Setup 6 wasn't found")
    DIST.mkdir(exist_ok=True)
    run(iscc, "/Q", f"/DVersion={version}", f"/DApp={APP}", f"/O{DIST}", ROOT / "packaging/setup.iss")
    return DIST / "BambuStudioMCP-Setup.exe"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-only", action="store_true")
    a = ap.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    shutil.rmtree(APP, ignore_errors=True)
    APP.mkdir(parents=True)
    python(), website(), licences(), guide(), icon()
    (APP / "installed.txt").write_text(version + "\n", encoding="utf-8")
    check()
    size = sum(f.stat().st_size for f in APP.rglob("*") if f.is_file()) / 1e6
    print(f"app folder: {size:.0f} MB")
    if not a.app_only:
        exe = installer(version)
        print(f"{exe}: {exe.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
