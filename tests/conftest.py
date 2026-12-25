"""Every test runs with its own empty data folder and an A1 chosen, never the user's real settings."""

import os
import tempfile

_home = tempfile.mkdtemp(prefix="bambu-mcp-tests-")
os.environ["BAMBU_MCP_HOME"] = _home
os.environ["BAMBU_MCP_NO_STUDIO"] = "1"  # tests may slice, but never open Studio's window or reach the printer
os.environ.pop("BAMBU_MCP_DATA_DIR", None)
os.environ.pop("BAMBU_MCP_JOBS_DIR", None)

import pytest  # noqa: E402

from bambu_mcp import settings  # noqa: E402

A1 = {"printer": {"model": "Bambu Lab A1", "nozzle": "0.4"}}


@pytest.fixture(autouse=True)
def fresh_settings():
    settings.path().unlink(missing_ok=True)
    settings.save(A1)
    yield


@pytest.fixture
def choose():
    """choose("Bambu Lab X1 Carbon") switches the printer for one test."""

    def pick(model, nozzle="0.4", **more):
        return settings.save({"printer": {"model": model, "nozzle": nozzle}, **more})

    return pick


@pytest.fixture
def start():
    """start() runs the server as its own program and returns a client for it."""
    from mcp_client import Client

    open_ = []

    def go():
        open_.append(Client())
        return open_[-1]

    yield go
    for c in open_:
        c.close()


def pytest_sessionfinish(session):
    import shutil

    shutil.rmtree(_home, ignore_errors=True)
