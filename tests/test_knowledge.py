from bambu_mcp.catalog import catalog
from bambu_mcp.knowledge.settings import _sections, lookup_setting


def test_brim_lookup_has_value_and_guide():
    r = {x["key"]: x for x in lookup_setting("brim")}
    assert r["brim_width"]["value"] == "5"
    assert "brim" in r["brim_width"]["guide"].lower()


def test_support_lookup():
    assert "enable_support" in [x["key"] for x in lookup_setting("support")]


def test_every_guide_key_is_a_real_setting():
    full = catalog()
    for title, keys, _ in _sections():
        for k in keys:
            if k.startswith("("):
                continue
            assert k in full, f"guide section '{title}' names unknown key {k}"
