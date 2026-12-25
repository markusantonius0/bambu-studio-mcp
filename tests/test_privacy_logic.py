import pytest

from bambu_mcp.privacy.logic import IDLE_REARM_S, ComboMatcher, State, combo_hash, should_block, validate_combo

CTRL_L, ALT_R, SHIFT_L, B, C = 0xA2, 0xA5, 0xA0, 0x42, 0x43
COMBO = combo_hash({0x11, 0x12, 0x10, B})  # Ctrl+Alt+Shift+B


def press(m, *keys):
    return [m.feed(k, True) for k in keys]


def test_combo_matches_any_order_and_sides():
    m = ComboMatcher(COMBO)
    assert press(m, B, SHIFT_L, ALT_R, CTRL_L)[-1] is True
    m2 = ComboMatcher(COMBO)
    assert press(m2, CTRL_L, ALT_R, SHIFT_L, B)[-1] is True


def test_extra_key_does_not_match():
    m = ComboMatcher(COMBO)
    assert not any(press(m, C, CTRL_L, ALT_R, SHIFT_L, B))


def test_release_then_complete():
    m = ComboMatcher(COMBO)
    press(m, CTRL_L, ALT_R, SHIFT_L, C)
    m.feed(C, False)
    assert m.feed(B, True) is True


def test_autorepeat_does_not_retrigger():
    m = ComboMatcher(COMBO)
    assert press(m, CTRL_L, ALT_R, SHIFT_L, B)[-1]
    assert m.feed(B, True) is False


@pytest.mark.parametrize("injected,armed,block", [(False, True, True), (True, True, False), (False, False, False), (True, False, False)])
def test_should_block(injected, armed, block):
    assert should_block(injected, armed) is block


def test_validate_combo():
    validate_combo({0x11, 0x12, B})
    for bad in ({0x11, B}, {0x41, 0x42, 0x43}, {0x10, 0x11, 0x12}):
        with pytest.raises(ValueError):
            validate_combo(bad)


def test_state_machine():
    s = State()
    s.on_physical_input(0)
    s.on_tick(1, remote=True, arm_requested=False)
    assert not s.armed  # never armed during RDP
    s.on_tick(2, remote=False, arm_requested=False)
    assert s.armed  # RDP handed back to console -> arm
    s.on_combo(3)
    assert not s.armed
    s.on_tick(4, remote=False, arm_requested=False)
    assert not s.armed  # user is at the PC
    s.on_tick(3 + IDLE_REARM_S + 1, remote=False, arm_requested=False)
    assert s.armed  # idle re-arm
    s.on_tick(10_000, remote=True, arm_requested=True)
    assert not s.armed  # remote always wins
