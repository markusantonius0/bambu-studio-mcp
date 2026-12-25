"""Connecting AI apps: only our entry changes, a backup is kept, and unreadable files are left alone."""

import json
import tomllib

import pytest

from bambu_mcp.setup import apps

JSON_APPS = ["claude-desktop", "gemini", "cursor", "vscode", "lmstudio"]


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    """A profile folder with a space and accents in its name."""
    home = tmp_path / "José Núñez"
    (home / "AppData" / "Roaming" / "Claude").mkdir(parents=True)
    (home / "AppData" / "Local").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setattr(apps, "server", lambda: (str(home / "Bambu Studio MCP" / "python.exe"), ["-I", "-m", "bambu_mcp.server"]))
    monkeypatch.setattr(apps, "_claude_exe", lambda: None)
    return home


def put(app_id, text, encoding="utf-8"):
    f = apps.files(apps.app(app_id))[0]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(text.encode(encoding))
    return f


@pytest.mark.parametrize("app_id", JSON_APPS)
def test_add_and_remove_keep_everything_else(app_id):
    old = {"theme": "dark", "mcpServers": {"other": {"command": "x", "args": ["é"]}}, "z": [1, 2]}
    f = put(app_id, json.dumps(old))
    r = apps.add(app_id)
    new = json.loads(f.read_text(encoding="utf-8"))
    ours = new["mcpServers"].pop("bambu-studio")
    assert new == old and ours["command"].endswith("python.exe") and "José" in ours["command"]
    assert json.loads(open(r["backups"][0], encoding="utf-8").read()) == old
    assert apps.is_added(apps.app(app_id))
    apps.add(app_id)  # again: still one entry
    apps.remove(app_id)
    assert json.loads(f.read_text(encoding="utf-8")) == old and not apps.is_added(apps.app(app_id))


@pytest.mark.parametrize("app_id", JSON_APPS + ["codex"])
def test_empty_missing_and_byte_order_mark(app_id):
    f = apps.files(apps.app(app_id))[0]
    f.unlink(missing_ok=True)
    apps.add(app_id)
    assert apps.is_added(apps.app(app_id))
    put(app_id, "")
    apps.add(app_id)
    put(app_id, "" if app_id == "codex" else '{"mcpServers": {}}', "utf-8-sig")
    apps.add(app_id)
    assert apps.is_added(apps.app(app_id))


@pytest.mark.parametrize("app_id,text", [(a, '{"mcpServers": {"x": 1,}} // note') for a in JSON_APPS] + [("codex", "[broken\nx=")])
def test_unreadable_file_is_left_alone(app_id, text):
    f = put(app_id, text)
    with pytest.raises(apps.AppError, match="wasn't changed"):
        apps.add(app_id)
    assert f.read_text(encoding="utf-8") == text and len(list(f.parent.iterdir())) == 1


CODEX = '''# my settings
model = "gpt"

[mcp_servers.other]
command = "npx" # keep this comment
args = ["-y", "[thing]"]

[mcp_servers.bambu-studio]
command = "old"
[mcp_servers.bambu-studio.env]
A = "1"

[profiles.x]
y = 1
'''


def test_codex_replaces_only_our_table():
    f = put("codex", CODEX)
    apps.add("codex")
    text = f.read_text(encoding="utf-8")
    d = tomllib.loads(text)
    assert d["mcp_servers"]["bambu-studio"]["tool_timeout_sec"] == 900 and "env" not in d["mcp_servers"]["bambu-studio"]
    assert d["mcp_servers"]["other"]["args"] == ["-y", "[thing]"] and d["profiles"] == {"x": {"y": 1}}
    assert "# my settings" in text and "# keep this comment" in text
    apps.remove("codex")
    d = tomllib.loads(f.read_text(encoding="utf-8"))
    assert "bambu-studio" not in d["mcp_servers"] and d["profiles"] == {"x": {"y": 1}}


def test_codex_written_another_way_is_refused():
    text = 'mcp_servers = { "bambu-studio" = { command = "x" } }\n'
    f = put("codex", text)
    with pytest.raises(apps.AppError):
        apps.add("codex")
    assert f.read_text(encoding="utf-8") == text


def test_claude_store_build_gets_both_files(fake_home):
    put("claude-desktop", json.dumps({"preferences": {"a": 1}}))
    store = fake_home / "AppData" / "Local" / "Packages" / "Claude_abc123"
    store.mkdir(parents=True)
    apps.add("claude-desktop")
    fs = apps.files(apps.app("claude-desktop"))
    assert len(fs) == 2 and all(json.loads(f.read_text(encoding="utf-8"))["mcpServers"]["bambu-studio"] for f in fs)
    assert json.loads(fs[1].read_text(encoding="utf-8"))["preferences"] == {"a": 1}  # the private copy starts from the ordinary file


def test_claude_store_one_broken_file_changes_neither(fake_home):
    f = put("claude-desktop", "{}")
    store = fake_home / "AppData" / "Local" / "Packages" / "Claude_abc" / "LocalCache" / "Roaming" / "Claude"
    store.mkdir(parents=True)
    (store / "claude_desktop_config.json").write_text("{oops")
    with pytest.raises(apps.AppError):
        apps.add("claude-desktop")
    assert f.read_text() == "{}"


def test_uninstall_takes_it_out_everywhere(fake_home):
    for a in ("cursor", "codex"):
        apps.add(a)
    put("gemini", '{broken "bambu-studio": ')
    other = put("lmstudio", '{"mcpServers":{"x":{"command":"C:/bambu-studio.exe"}}}')
    problems = apps.remove_everywhere()
    assert not apps.is_added(apps.app("cursor")) and not apps.is_added(apps.app("codex"))
    assert len(problems) == 1 and "Gemini" in problems[0]
    assert other.read_text() == '{"mcpServers":{"x":{"command":"C:/bambu-studio.exe"}}}' and len(list(other.parent.iterdir())) == 1  # only mentions the program


def test_claude_code_is_a_command(monkeypatch):
    assert "claude mcp add --scope user --transport stdio bambu-studio -- " in apps.paste_text(apps.app("claude-code"))
    calls = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(apps, "_claude_exe", lambda: "claude.exe")
    monkeypatch.setattr(apps.subprocess, "run", lambda c, **k: calls.append(c) or R())
    apps.add("claude-code")
    assert calls[-1][1:9] == ["mcp", "add", "--scope", "user", "--transport", "stdio", "bambu-studio", "--"]
