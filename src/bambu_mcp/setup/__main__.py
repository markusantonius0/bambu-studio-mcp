"""python -m bambu_mcp.setup [--page NAME] [--no-browser] [--remove-everything-added]"""

from __future__ import annotations

import argparse
import sys
import webbrowser


def main() -> int:
    ap = argparse.ArgumentParser(prog="setup")
    ap.add_argument("--page", default="")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--uninstall", action="store_true", help="take back what setup added to AI apps and Windows")
    a = ap.parse_args()
    if a.uninstall:
        from . import apps, extras

        problems = apps.remove_everywhere() + extras.remove_everywhere()
        print("\n".join(problems))
        return 0
    from . import running

    url = running()
    if url is None:
        from .server import SetupServer

        srv = SetupServer()
        url = srv.url
        if not a.no_browser:
            webbrowser.open(url + (f"#{a.page}" if a.page else ""))
        elif sys.stdout:
            print(url, flush=True)
        srv.serve()
    elif not a.no_browser:
        webbrowser.open(url + (f"#{a.page}" if a.page else ""))
    elif sys.stdout:
        print(url, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
