"""Run all tests, a few files at a time side by side.   python tools/test.py [pytest options]"""

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(f: Path) -> tuple[Path, int, str]:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", str(f), *sys.argv[1:]],
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return f, p.returncode, p.stdout + p.stderr


t = time.time()
files = sorted((ROOT / "tests").glob("test_*.py"), key=lambda f: -f.stat().st_size)
bad = 0
with ThreadPoolExecutor(4) as ex:
    for f, code, out in ex.map(run, files):
        last = out.strip().splitlines()[-1] if out.strip() else "no output"
        print(f"{'ok  ' if code == 0 else 'FAIL'} {f.name}: {last}")
        if code not in (0, 5):
            bad += 1
            print(out[-3000:])
print(f"{len(files)} files, {bad} failed, {time.time() - t:.0f} s")
sys.exit(bool(bad))
