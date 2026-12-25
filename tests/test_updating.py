"""Don't start Bambu Studio while the user is updating it (the bed guard restarted
Studio every minute during an update and broke it)."""

from bambu_mcp.studio_ui.updating import GRACE_S, installers, update_reason


def test_installer_processes_are_recognised():
    procs = ["explorer.exe", "bambu-studio.exe", "Bambu_Studio_win-v02.09.02.62.exe", "python.exe", "Au_.exe"]
    assert installers(procs) == ["Bambu_Studio_win-v02.09.02.62.exe", "Au_.exe"]
    assert installers(["bambu-studio.exe", "python.exe", "pythonw.exe"]) == []  # Studio itself isn't an installer
    assert installers(["BambuStudio_Setup_2.10.exe"]) == ["BambuStudio_Setup_2.10.exe"]


def test_update_reason():
    now = 1_000_000.0
    old_exe = now - 86400
    assert update_reason(["Bambu_Studio_win-v02.09.02.62.exe"], old_exe, now, None)  # installer running
    assert update_reason([], old_exe, now, None) is None  # nothing going on
    assert update_reason([], old_exe, now, now - 60)  # installer finished a minute ago: still settling
    assert update_reason([], old_exe, now, now - GRACE_S - 1) is None
    assert update_reason([], now - 30, now, None)  # Studio's program file just changed


def test_stop_restarting_studio_that_keeps_going_away():
    from bambu_mcp.studio_ui.updating import MAX_STARTS, START_WINDOW_S, too_many_starts

    now = 1_000_000.0
    assert not too_many_starts([], now)
    assert too_many_starts([now - 60 * i for i in range(MAX_STARTS)], now)  # 11:44, 11:45, 11:46...
    assert not too_many_starts([now - START_WINDOW_S - 1] * MAX_STARTS, now)


def _no_studio(monkeypatch):
    import pytest

    from bambu_mcp import bedguard
    from bambu_mcp.studio_ui import device

    def none(*a, **k):
        raise device.StudioNotReady("no Studio")

    monkeypatch.setattr(device, "DevicePage", none)
    monkeypatch.setattr(bedguard, "_server_window", lambda: frozenset())
    monkeypatch.setattr(bedguard, "log_event", lambda *a, **k: None)
    monkeypatch.setattr(bedguard, "_own_studio", None)
    monkeypatch.setattr(bedguard, "_starts", [])
    monkeypatch.setattr("bambu_mcp.power.plug_state", lambda: "on")  # never ask the real plug
    started = []

    class Popen:
        pid = 1

        def __init__(self, *a, **k):
            started.append(a)
            raise device.StudioNotReady("started (stop here)")

    monkeypatch.setattr("subprocess.Popen", Popen)
    return bedguard, device, started, pytest


def test_bedguard_waits_while_studio_updates(monkeypatch):
    bedguard, device, started, pytest = _no_studio(monkeypatch)
    monkeypatch.setattr("bambu_mcp.studio_ui.updating.updating", lambda: "Bambu Studio is being updated")
    with pytest.raises(device.StudioNotReady, match="updated"):
        bedguard.ensure_device_page()
    assert started == []


def test_bedguard_stops_restarting_studio_that_keeps_closing(monkeypatch):
    import time

    bedguard, device, started, pytest = _no_studio(monkeypatch)
    monkeypatch.setattr("bambu_mcp.studio_ui.updating.updating", lambda: None)
    monkeypatch.setattr(bedguard, "_starts", [time.time() - 60, time.time() - 120, time.time() - 180])
    with pytest.raises(device.StudioNotReady, match="keeps closing"):
        bedguard.ensure_device_page()
    assert started == []


def test_bedguard_opens_studio_only_when_the_printer_may_be_on(monkeypatch):
    """With a smart plug set up, open Studio only while it is on."""
    from bambu_mcp import power, settings

    settings.save({"features": {"plug": True}})

    bedguard, device, started, pytest = _no_studio(monkeypatch)
    monkeypatch.setattr("bambu_mcp.studio_ui.updating.updating", lambda: None)
    def down():
        raise power.PowerError("can't be reached")

    monkeypatch.delenv("BAMBU_MCP_NO_STUDIO")  # Popen is replaced here
    for state, why in ((lambda: "off", "plug is off"), (lambda: "unavailable", "can't say"), (down, "can't say")):
        monkeypatch.setattr(power, "plug_state", state)
        with pytest.raises(device.StudioNotReady, match=why):
            bedguard.ensure_device_page()
    assert started == []

    monkeypatch.setattr(power, "plug_state", lambda: "on")
    with pytest.raises(device.StudioNotReady, match="stop here"):
        bedguard.ensure_device_page()
    assert len(started) == 1


def test_printer_tools_dont_open_studio_unless_the_plug_is_on(monkeypatch):
    """With a smart plug set up, open Studio only while it is on."""
    import pytest

    from bambu_mcp import power, settings

    settings.save({"features": {"plug": True}})
    from bambu_mcp.studio_ui import device, printer

    monkeypatch.setattr(printer, "own_window", lambda *a, **k: pytest.fail("Studio must not be opened"))
    for state, why in ((lambda: "off", "switched off"), (lambda: "unavailable", "may be off")):
        monkeypatch.setattr(power, "plug_state", state)
        with pytest.raises(device.StudioNotReady, match=why):
            printer.device_page()


def test_bedguard_closes_its_studio_windows_when_the_plug_goes_off(monkeypatch):
    from bambu_mcp import bedguard
    from bambu_mcp.studio_ui import preview

    events, killed = [], []

    class Proc:
        pid = 7

        def poll(self):
            return None

        def kill(self):
            killed.append(self.pid)

    monkeypatch.setattr(bedguard, "_own_studio", Proc())
    monkeypatch.setattr(bedguard, "log_event", lambda *a, **k: events.append((a, k)))
    monkeypatch.setattr(preview, "close_own_window", lambda: 9)
    bedguard.close_studio_when_off()
    assert killed == [7] and bedguard._own_studio is None
    assert [k["pid"] for _, k in events] == [7, 9]


def test_mcp_server_doesnt_start_studio_during_an_update(monkeypatch):
    import pytest

    from bambu_mcp.studio_ui import preview

    monkeypatch.setattr("bambu_mcp.studio_ui.updating.updating", lambda: "Bambu Studio is being updated")
    monkeypatch.setattr(preview, "_load_state", lambda: {})
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: pytest.fail("Studio must not be started"))
    with pytest.raises(preview.StudioUpdating, match="updated"):
        preview.open_own_window()


def test_quiet_start_finds_what_studio_covers():
    from bambu_mcp.studio_ui.quiet import covering

    # front to back: taskbar, splash, editor, browser, main window
    stack = [(10, 1), (20, 99), (30, 2), (40, 3), (50, 99)]
    assert covering(stack, 99) == [20]
    assert covering([(30, 2), (40, 3), (50, 99)], 99) == []  # already behind everything
    assert covering([(50, 99)], 99) == []


def test_sending_studio_back_ignores_its_owned_popups(monkeypatch):
    """Without SWP_NOOWNERZORDER Studio came to the front at every check."""
    from bambu_mcp.studio_ui import device

    calls = []

    class User32:
        def SetWindowPos(self, *a):
            calls.append(a)

    monkeypatch.setattr(device, "user32", User32())
    device.send_to_back(5)
    assert calls[0][:2] == (5, device.HWND_BOTTOM)
    assert calls[0][-1] & device.SWP_NOOWNERZORDER and calls[0][-1] & device.SWP_NOACTIVATE
