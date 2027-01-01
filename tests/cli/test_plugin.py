# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import json
from pathlib import Path

import pytest

from synthadoc.cli.main import app  # noqa: F401 - prevents circular import
from synthadoc.cli.plugin import _set_reading_view_default, _patch_workspace_reading_view


def test_set_reading_view_default_creates_app_json(tmp_path):
    """When app.json is absent, it is created with all three Obsidian settings."""
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / ".obsidian").mkdir()

    result = _set_reading_view_default(wiki)
    assert result is True

    app_json = wiki / ".obsidian" / "app.json"
    assert app_json.exists()
    data = json.loads(app_json.read_text(encoding="utf-8"))
    assert data["defaultViewMode"] == "preview"
    assert data["newFileLocation"] == "folder"
    assert data["newFileFolderPath"] == "wiki"


def test_set_reading_view_default_preserves_other_keys(tmp_path):
    """Existing keys in app.json are preserved alongside the three managed settings."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    app_json = wiki / ".obsidian" / "app.json"
    app_json.write_text(
        json.dumps({"theme": "obsidian", "fontSize": 14}), encoding="utf-8"
    )

    _set_reading_view_default(wiki)

    data = json.loads(app_json.read_text(encoding="utf-8"))
    assert data["defaultViewMode"] == "preview"
    assert data["newFileLocation"] == "folder"
    assert data["newFileFolderPath"] == "wiki"
    assert data["theme"] == "obsidian"
    assert data["fontSize"] == 14


def test_set_reading_view_default_idempotent(tmp_path):
    """Returns False (no-op) when all three managed settings are already correct."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    app_json = wiki / ".obsidian" / "app.json"
    original = json.dumps({
        "defaultViewMode": "preview",
        "newFileLocation": "folder",
        "newFileFolderPath": "wiki",
        "theme": "dark",
    })
    app_json.write_text(original, encoding="utf-8")

    result = _set_reading_view_default(wiki)
    assert result is False
    data = json.loads(app_json.read_text(encoding="utf-8"))
    assert data["defaultViewMode"] == "preview"
    assert data["theme"] == "dark"


def test_set_reading_view_default_writes_when_new_file_settings_missing(tmp_path):
    """Returns True and writes when defaultViewMode is correct but new-file settings are absent."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    app_json = wiki / ".obsidian" / "app.json"
    app_json.write_text(json.dumps({"defaultViewMode": "preview"}), encoding="utf-8")

    result = _set_reading_view_default(wiki)
    assert result is True
    data = json.loads(app_json.read_text(encoding="utf-8"))
    assert data["newFileLocation"] == "folder"
    assert data["newFileFolderPath"] == "wiki"


def test_set_reading_view_default_malformed_json(tmp_path):
    """Malformed app.json is healed: treated as empty dict, written with all three settings."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    app_json = wiki / ".obsidian" / "app.json"
    app_json.write_text("{ not valid json }", encoding="utf-8")

    result = _set_reading_view_default(wiki)
    assert result is True
    data = json.loads(app_json.read_text(encoding="utf-8"))
    assert data["defaultViewMode"] == "preview"
    assert data["newFileLocation"] == "folder"
    assert data["newFileFolderPath"] == "wiki"


def test_set_reading_view_default_creates_obsidian_dir(tmp_path):
    """If .obsidian/ does not exist, it is created."""
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    # .obsidian does NOT exist

    result = _set_reading_view_default(wiki)
    assert result is True
    assert (wiki / ".obsidian" / "app.json").exists()


# ---------------------------------------------------------------------------
# _patch_workspace_reading_view
# ---------------------------------------------------------------------------

def _make_workspace(leaves: list[dict]) -> dict:
    """Build a minimal workspace.json structure with the given leaf state dicts."""
    children = [
        {
            "id": f"leaf{i}",
            "type": "leaf",
            "state": {
                "type": leaf.get("type", "markdown"),
                "state": {k: v for k, v in leaf.items() if k != "type"},
            },
        }
        for i, leaf in enumerate(leaves)
    ]
    return {"main": {"id": "root", "type": "split", "children": children}}


def test_patch_workspace_no_file(tmp_path):
    """Returns False when workspace.json does not exist."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    assert _patch_workspace_reading_view(wiki) is False


def test_patch_workspace_patches_source_leaves(tmp_path):
    """Markdown leaves with mode=source are switched to mode=preview."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    ws_json = wiki / ".obsidian" / "workspace.json"
    workspace = _make_workspace([{"mode": "source", "file": "wiki/note.md"}])
    ws_json.write_text(json.dumps(workspace), encoding="utf-8")

    result = _patch_workspace_reading_view(wiki)
    assert result is True
    data = json.loads(ws_json.read_text(encoding="utf-8"))
    leaf_state = data["main"]["children"][0]["state"]["state"]
    assert leaf_state["mode"] == "preview"


def test_patch_workspace_idempotent(tmp_path):
    """Already-preview leaves are left unchanged; returns False."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    ws_json = wiki / ".obsidian" / "workspace.json"
    workspace = _make_workspace([{"mode": "preview", "file": "wiki/note.md"}])
    ws_json.write_text(json.dumps(workspace), encoding="utf-8")

    result = _patch_workspace_reading_view(wiki)
    assert result is False


def test_patch_workspace_skips_non_markdown_leaves(tmp_path):
    """Non-markdown leaves (e.g. file-explorer) are not touched."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    ws_json = wiki / ".obsidian" / "workspace.json"
    workspace = _make_workspace([{"type": "file-explorer"}])
    ws_json.write_text(json.dumps(workspace), encoding="utf-8")

    result = _patch_workspace_reading_view(wiki)
    assert result is False


def test_patch_workspace_malformed_json(tmp_path):
    """Malformed workspace.json is left untouched; returns False."""
    wiki = tmp_path / "wiki"
    (wiki / ".obsidian").mkdir(parents=True)
    ws_json = wiki / ".obsidian" / "workspace.json"
    ws_json.write_text("{ not valid }", encoding="utf-8")

    result = _patch_workspace_reading_view(wiki)
    assert result is False
    assert ws_json.read_text(encoding="utf-8") == "{ not valid }"


def test_installing_the_plugin_does_not_need_to_copy_file_times(monkeypatch, tmp_path):
    """shutil.copy2 sets the file times, which another account's file refuses (PermissionError)."""
    import shutil
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(plugin, "_PLUGIN_SRC", src)

    def refuse(*a, **kw):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(shutil, "copy2", refuse)
    wiki = tmp_path / "wiki"; wiki.mkdir()
    assert sorted(plugin._install_plugin_into(wiki)) == sorted(plugin._PLUGIN_FILES)


def test_the_plugin_files_are_not_writable_by_other_accounts(monkeypatch, tmp_path):
    """Under umask 0000 (docker exec) a plain copy gives 666: another account could change main.js."""
    import os, stat
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(plugin, "_PLUGIN_SRC", src)
    wiki = tmp_path / "wiki"; wiki.mkdir()
    old = os.umask(0)
    try:
        copied = plugin._install_plugin_into(wiki)
    finally:
        os.umask(old)
    dest = wiki / ".obsidian" / "plugins" / plugin._PLUGIN_ID
    assert sorted(copied) == sorted(plugin._PLUGIN_FILES)
    if os.name == "posix":
        for name in copied:
            assert stat.S_IMODE(os.stat(dest / name).st_mode) == 0o644, name


def test_each_plugin_file_is_chmoded_to_644_after_the_copy(monkeypatch, tmp_path):
    import os
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(plugin, "_PLUGIN_SRC", src)
    calls = _spy_plugin_chmod(monkeypatch)
    plugin._install_plugin_into(tmp_path / "wiki")
    assert set(calls) == {(n, 0o644) for n in (*plugin._PLUGIN_FILES, "data.json")}


def test_a_chmod_the_system_refuses_does_not_fail_the_plugin_install(monkeypatch, tmp_path):
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(plugin, "_PLUGIN_SRC", src)

    def refuse(p, m):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(plugin.os, "chmod", refuse)
    assert sorted(plugin._install_plugin_into(tmp_path / "wiki")) == sorted(plugin._PLUGIN_FILES)


# ── every file the plugin commands write is 644, not 666, under umask 0000 ──

def _spy_plugin_chmod(monkeypatch, current=0o666):
    """Record chmod calls. *current* is the mode every file appears to have (666 is what umask 0000
    gives), so the test does not depend on the umask of the machine or on the operating system."""
    import os
    from synthadoc.cli import plugin
    calls = []
    monkeypatch.setattr(plugin, "_mode_of", lambda path: current)
    monkeypatch.setattr(plugin.os, "chmod", lambda p, m: calls.append((os.path.basename(p), m)))
    return calls


def test_data_json_is_set_to_644(monkeypatch, tmp_path):
    from synthadoc.cli import plugin
    calls = _spy_plugin_chmod(monkeypatch)
    wiki = tmp_path / "w"; (wiki / ".synthadoc").mkdir(parents=True)
    pdir = wiki / ".obsidian" / "plugins" / "synthadoc"; pdir.mkdir(parents=True)
    plugin._write_plugin_data(wiki, pdir)
    assert ("data.json", 0o644) in calls


def test_community_plugins_json_is_set_to_644(monkeypatch, tmp_path):
    from synthadoc.cli import plugin
    calls = _spy_plugin_chmod(monkeypatch)
    plugin._update_community_plugins(tmp_path, "dataview", "synthadoc")
    assert ("community-plugins.json", 0o644) in calls


def test_the_downloaded_dataview_files_are_set_to_644(monkeypatch, tmp_path):
    from synthadoc.cli import plugin

    class Reply:
        status_code = 200
        content = b"x"
        def raise_for_status(self): pass
    monkeypatch.setattr(plugin.httpx, "get", lambda *a, **kw: Reply())
    calls = _spy_plugin_chmod(monkeypatch)
    assert plugin._install_dataview(tmp_path) == "installed"
    assert sorted(calls) == sorted((n, 0o644) for n in ("main.js", "manifest.json", "styles.css"))


def test_a_new_app_json_is_set_to_644(monkeypatch, tmp_path):
    """workspace.json is only ever rewritten where it exists, so it keeps its mode (tested below)."""
    from synthadoc.cli import plugin
    calls = _spy_plugin_chmod(monkeypatch)
    (tmp_path / ".obsidian").mkdir()
    plugin._set_reading_view_default(tmp_path)
    assert ("app.json", 0o644) in calls


# ── a file we rewrite is never left group- or world-writable, never loosened ─

def test_a_tighter_mode_is_left_alone(monkeypatch, tmp_path):
    from synthadoc.cli import plugin
    wiki = tmp_path / "w"; (wiki / ".synthadoc").mkdir(parents=True)
    pdir = wiki / ".obsidian" / "plugins" / "synthadoc"; pdir.mkdir(parents=True)
    (pdir / "data.json").write_text('{"mine": 1}', encoding="utf-8")
    calls = _spy_plugin_chmod(monkeypatch, current=0o600)
    plugin._write_plugin_data(wiki, pdir)
    assert calls == []
    assert '"mine": 1' in (pdir / "data.json").read_text(encoding="utf-8")     # still updated


@pytest.mark.parametrize("current, expected", [
    (0o666, 0o644),      # what umask 0000 gives, or a template copied under it
    (0o664, 0o644),
    (0o646, 0o644),
    (0o777, 0o755),
])
def test_a_rewritten_file_loses_group_and_other_write(monkeypatch, tmp_path, current, expected):
    from synthadoc.cli import plugin
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian" / "app.json").write_text("{}", encoding="utf-8")     # as a template leaves it
    calls = _spy_plugin_chmod(monkeypatch, current=current)
    plugin._set_reading_view_default(tmp_path)
    assert calls == [("app.json", expected)]


@pytest.mark.parametrize("current", [0o644, 0o640, 0o600, 0o400, 0o755])
def test_a_mode_with_no_group_or_other_write_is_not_touched(monkeypatch, tmp_path, current):
    from synthadoc.cli import plugin
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian" / "community-plugins.json").write_text("[]", encoding="utf-8")
    calls = _spy_plugin_chmod(monkeypatch, current=current)
    plugin._update_community_plugins(tmp_path, "dataview")
    assert calls == []


def test_dataview_files_already_there_are_limited_too(monkeypatch, tmp_path):
    from synthadoc.cli import plugin

    class Reply:
        status_code = 200
        content = b"x"
        def raise_for_status(self): pass
    monkeypatch.setattr(plugin.httpx, "get", lambda *a, **kw: Reply())
    dv = tmp_path / ".obsidian" / "plugins" / plugin._DATAVIEW_ID; dv.mkdir(parents=True)
    (dv / "manifest.json").write_text("old", encoding="utf-8")
    calls = _spy_plugin_chmod(monkeypatch)
    plugin._install_dataview(tmp_path)
    assert sorted(calls) == [("main.js", 0o644), ("manifest.json", 0o644), ("styles.css", 0o644)]


def test_a_reinstall_limits_a_wide_plugin_file_and_leaves_a_tight_one(monkeypatch, tmp_path):
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(plugin, "_PLUGIN_SRC", src)
    wiki = tmp_path / "wiki"; wiki.mkdir()
    plugin._install_plugin_into(wiki)
    calls = _spy_plugin_chmod(monkeypatch, current=0o600)
    plugin._install_plugin_into(wiki)
    assert calls == []
    calls = _spy_plugin_chmod(monkeypatch, current=0o666)
    plugin._install_plugin_into(wiki)
    assert set(calls) == {(n, 0o644) for n in (*plugin._PLUGIN_FILES, "data.json")}


# ── the folders the plugin commands make ─────────────────────────────────────

def _spy_mkdir(monkeypatch):
    from pathlib import Path
    modes = []
    real = Path.mkdir

    def spy(self, mode=0o777, parents=False, exist_ok=False):
        modes.append(mode)
        return real(self, mode=mode, parents=parents, exist_ok=exist_ok)
    monkeypatch.setattr(Path, "mkdir", spy)
    return modes


def test_the_plugin_folders_are_made_755_not_by_the_umask(monkeypatch, tmp_path):
    """Under umask 0000 a plain mkdir gives 777, and another account can then replace main.js."""
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(plugin, "_PLUGIN_SRC", src)

    class Reply:
        status_code = 200
        content = b"x"
        def raise_for_status(self): pass
    monkeypatch.setattr(plugin.httpx, "get", lambda *a, **kw: Reply())
    wiki = tmp_path / "wiki"; wiki.mkdir()
    modes = _spy_mkdir(monkeypatch)
    plugin._install_plugin_into(wiki)
    plugin._install_dataview(wiki)
    plugin._update_community_plugins(wiki, "dataview")
    plugin._set_reading_view_default(wiki)
    assert modes and all(m == 0o755 for m in modes), modes


def test_real_plugin_folders_are_755_under_umask_zero(tmp_path):
    import os, stat
    from synthadoc.cli import plugin
    src = tmp_path / "src"; src.mkdir()
    for name in plugin._PLUGIN_FILES:
        (src / name).write_text("x", encoding="utf-8")
    wiki = tmp_path / "wiki"; wiki.mkdir()
    old = os.umask(0)
    try:
        orig, plugin._PLUGIN_SRC = plugin._PLUGIN_SRC, src
        try:
            plugin._install_plugin_into(wiki)
        finally:
            plugin._PLUGIN_SRC = orig
    finally:
        os.umask(old)
    folders = [wiki / ".obsidian", wiki / ".obsidian" / "plugins", wiki / ".obsidian" / "plugins" / plugin._PLUGIN_ID]
    assert all(f.is_dir() for f in folders)
    if os.name == "posix":
        assert [stat.S_IMODE(os.stat(f).st_mode) for f in folders] == [0o755] * 3
