import pytest

pytest.importorskip("pywinauto")

from bambu_mcp.bedguard import COOLDOWN_S, Guard
from bambu_mcp.studio_ui.device import DeviceStatus


def st(bed=65, bed_t=65, noz=220, noz_t=220, layer=10, total=30, pct=40, stage="Printing", job="part"):
    return DeviceStatus(noz, noz_t, bed, bed_t, layer, total, pct, stage, job)


def test_recovers_when_bed_target_drops_to_zero():
    g = Guard()
    assert g.observe(st(), False, 0).kind == "none"
    a = g.observe(st(bed=38, bed_t=0, noz_t=90), False, 1)
    assert a.kind == "recover" and a.bed_target == 65


def test_recovers_on_hms_dialog_even_before_target_updates():
    g = Guard()
    g.observe(st(), False, 0)
    assert g.observe(st(), True, 1).kind == "recover"


def test_normal_end_of_print_is_left_alone():
    g = Guard()
    g.observe(st(layer=29), False, 0)
    assert g.observe(st(layer=30, pct=100, bed_t=0, stage="Finished"), False, 1).kind == "none"


def test_cancelled_print_is_left_alone():
    g = Guard()
    g.observe(st(), False, 0)
    assert g.observe(st(bed_t=0, stage="Idle"), False, 1).kind == "none"


def test_cooldown_then_gives_up_after_repeats():
    g = Guard()
    g.observe(st(), False, 0)
    t = 1
    kinds = []
    for _ in range(4):
        kinds.append(g.observe(st(bed_t=0), False, t).kind)
        assert g.observe(st(bed_t=0), False, t + 1).kind == "none"  # cooldown
        t += COOLDOWN_S + 1
    assert kinds == ["recover", "recover", "recover", "give_up"]
    assert g.observe(st(bed_t=0), False, t + 100).kind == "none"  # stays given up


def test_no_reheat_if_bed_already_hot():
    g = Guard()
    g.observe(st(), False, 0)
    assert g.observe(st(bed=90, bed_t=0), False, 1).kind == "give_up"


def test_new_job_resets_state():
    g = Guard()
    g.observe(st(), False, 0)
    for t in (1, 30, 60):
        g.observe(st(bed_t=0), False, t)
    g.observe(st(job="next", bed_t=60), False, 100)
    a = g.observe(st(job="next", bed_t=0), False, 101)
    assert a.kind == "recover" and a.bed_target == 60


def _replay(rows):
    """rows: (t, nozzle, nozzle_t, bed, bed_t, layer, pct, stage) recorded from the live printer."""
    g, actions = Guard(), []
    for t, n, nt, b, bt, layer, pct, stage in rows:
        a = g.observe(st(bed=b, bed_t=bt, noz=n, noz_t=nt, layer=layer, total=30, pct=pct, stage=stage, job="H_fixed"), False, t)
        actions.append(a.kind)
    return actions


def test_recorded_normal_finish_is_left_alone():
    # Studio 02.09.01.70
    rows = [
        (0, 221, 220, 65, 65, 30, 93, "Printing"),
        (19, 219, 220, 64, 65, 30, 95, "Printing"),
        (31, 220, 220, 64, 65, 30, 97, ""),
        (35, 221, 220, 64, 0, 30, 97, ""),
        (50, 221, 0, 63, 0, 30, 97, ""),
        (65, 207, 0, 63, 0, 30, 100, ""),
    ]
    assert _replay(rows) == ["none"] * 6


def test_recorded_mid_print_fault_is_recovered():
    # bed reading 63 -> 38, target -> 0, nozzle to standby
    rows = [
        (0, 220, 220, 64, 65, 26, 76, "Printing"),
        (16, 220, 220, 38, 65, 26, 77, "Printing"),
        (32, 219, 90, 31, 0, 26, 78, "Printing"),
    ]
    assert _replay(rows) == ["none", "none", "recover"]


def test_nozzle_off_is_not_paused():
    g = Guard()
    g.observe(st(), False, 0)
    assert not g.paused(st(noz_t=0))


def test_paused_detection():
    g = Guard()
    g.observe(st(), False, 0)
    assert g.paused(st(noz_t=90))
    assert not g.paused(st(noz_t=220))


def test_recovery_log_includes_pre_fault_trace(tmp_path, monkeypatch):
    import json

    from bambu_mcp import bedguard

    monkeypatch.setattr(bedguard, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(bedguard, "toast", lambda *a: None)

    class FakePage:
        def read(self):
            return st(bed=33, bed_t=0, noz_t=90)

        def dialogs(self):
            return []

    g = Guard(expected_bed=65, expected_nozzle=220)
    trace = [bedguard.trace_entry(st(bed=b), False, 1_700_000_000 + i) for i, b in enumerate((64, 63, 38))]
    bedguard.recover(FakePage(), g, bedguard.Action("recover", 65), dry_run=True, trace=trace)
    rec = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8"))
    assert [row[1] for row in rec["trace"]] == [64, 63, 38]
    assert rec["trace"][0][2] == 65 and rec["trace"][0][5] == "Printing"


def test_restarted_guard_remembers_the_bed_target(tmp_path, monkeypatch):
    # The guard was restarted seconds after a recovery; the printer dropped the bed
    # target again and the fresh guard, never having seen 65 C, did nothing for 50 min.
    from bambu_mcp import bedguard, config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    g1 = Guard(recall=bedguard.recall_bed)
    g1.observe(st(bed_t=65, job="winder"), False, 0)
    bedguard.remember_bed(g1)
    g2 = Guard(recall=bedguard.recall_bed)  # after a restart
    dropped = st(bed=24, bed_t=0, noz_t=90, layer=0, total=16, stage="Changing filament", job="winder")
    a = g2.observe(dropped, True, 100)
    assert a.kind == "recover" and a.bed_target == 65
    assert bedguard.recall_bed("other job") is None


# The bed faulted while the printer was homing, before layer 1. The guard had
# never seen a non-zero bed target for the job (trace: target 0, bed 14 C, nozzle 90 standby,
# "Homing toolhead", dialog up), so it did nothing; once a target showed it set the bed but
# didn't resume because it had never seen the nozzle at print temperature.
HOMING_FAULT = dict(bed=14, bed_t=0, noz=89, noz_t=90, layer=0, total=286, pct=0, stage="Homing toolhead", job="Case Cover")


def test_fault_before_any_target_seen_uses_default_bed():
    from bambu_mcp import config

    a = Guard().observe(st(**HOMING_FAULT), True, 0)
    assert a.kind == "recover" and a.bed_target == config.DEFAULT_BED_C


def test_fault_while_homing_counts_as_paused():
    g = Guard()
    g.observe(st(**HOMING_FAULT), True, 0)
    assert g.paused(st(**HOMING_FAULT))
    assert not g.paused(st(**{**HOMING_FAULT, "noz_t": 140}))  # homing temperature, not standby


def test_recover_presses_the_dialogs_resume_button(tmp_path, monkeypatch):
    from bambu_mcp import bedguard

    monkeypatch.setattr(bedguard, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(bedguard, "toast", lambda *a: None)
    monkeypatch.setattr(bedguard, "get_hold", lambda: None)
    done = []

    class FakePage:
        bed_t = 0

        def read(self):
            return st(**{**HOMING_FAULT, "bed_t": self.bed_t})

        def dialogs(self):
            return [(7, "Warning", ["Heatbed temperature malfunction", "[0300-8009 124603]", "Resume Printing"])]

        def set_bed_target(self, c):
            done.append(("bed", c))
            self.bed_t = c

        def click_dialog_button(self, hwnd, label):
            done.append(("dialog", hwnd, label))
            return True

        def close_dialog(self, hwnd):
            done.append(("close", hwnd))

        def click_pause_resume(self):
            done.append("pause_btn")

    monkeypatch.setattr(bedguard, "POST_RESUME_S", 0)
    bedguard.recover(FakePage(), Guard(), bedguard.Action("recover", 65), dry_run=False)
    assert done == [("bed", 65), ("dialog", 7, "Resume Printing")]


# Every recovery logged so far read the bed target back as 0. The guard set it and
# pressed Resume straight after; the printer resumed with the bed off and faulted again.
class SlowBedPage:
    """Takes the bed target only on the n-th try; resuming drops it to 0 once."""

    def __init__(self, takes_on=2, resume_drops=False):
        self.takes_on, self.resume_drops, self.tries, self.bed_t, self.log = takes_on, resume_drops, 0, 0, []

    def read(self):
        return st(**{**HOMING_FAULT, "bed_t": self.bed_t})

    def set_bed_target(self, c):
        self.tries += 1
        self.log.append(("bed", c))
        if self.tries >= self.takes_on:
            self.bed_t = c

    def dialogs(self):
        return [(7, "Warning", ["Heatbed temperature malfunction", "[0300-8009 115211]", "Resume Printing"])]

    def click_dialog_button(self, hwnd, label):
        self.log.append("resume")
        if self.resume_drops:
            self.bed_t, self.resume_drops = 0, False
        return True

    def close_dialog(self, hwnd):
        pass


@pytest.fixture
def quick(tmp_path, monkeypatch):
    from bambu_mcp import bedguard

    monkeypatch.setattr(bedguard, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(bedguard, "toast", lambda *a: None)
    monkeypatch.setattr(bedguard, "get_hold", lambda: None)
    monkeypatch.setattr(bedguard, "BED_CONFIRM_S", 0)
    monkeypatch.setattr(bedguard, "POST_RESUME_S", 0)
    return bedguard


def _last_event(bedguard):
    import json

    return json.loads(bedguard.EVENTS_FILE.read_text(encoding="utf-8").splitlines()[-1])


def test_bed_target_is_confirmed_before_resuming(quick):
    page = SlowBedPage(takes_on=2)
    quick.recover(page, Guard(), quick.Action("recover", 65), dry_run=False)
    assert page.log == [("bed", 65), ("bed", 65), "resume"]
    rec = _last_event(quick)
    assert rec["bed_tries"] == 2 and rec["bed_target_after"] == 65


def test_bed_target_set_again_if_resume_drops_it(quick):
    page = SlowBedPage(takes_on=1, resume_drops=True)
    quick.recover(page, Guard(), quick.Action("recover", 65), dry_run=False)
    assert page.log == [("bed", 65), "resume", ("bed", 65)]
    rec = _last_event(quick)
    assert rec["bed_reapplied"] == 1 and rec["bed_target_after"] == 65


def test_bed_target_that_never_takes_is_logged(quick):
    page = SlowBedPage(takes_on=99)
    quick.recover(page, Guard(), quick.Action("recover", 65), dry_run=False)
    assert page.log.count(("bed", 65)) == quick.BED_TRIES * 2  # before resuming and after
    assert _last_event(quick)["bed_tries"] == 0


def test_blind_restart_only_when_device_tab_lost_for_a_while():
    from bambu_mcp.bedguard import BLIND_RESTART_GAP_S, BLIND_RESTART_S, blind_restart_due

    lost = "No Bambu Studio window with the Device tab loaded"
    off = "The Device tab's Control panel shows no temperatures (window minimized?)"
    long_ago = BLIND_RESTART_GAP_S + 1
    assert blind_restart_due(lost, BLIND_RESTART_S, long_ago)
    assert not blind_restart_due(lost, BLIND_RESTART_S - 1, long_ago)  # not yet
    assert not blind_restart_due(lost, BLIND_RESTART_S, 60)  # just restarted
    assert not blind_restart_due(off, 3600, long_ago)  # printer off: the tab is there
