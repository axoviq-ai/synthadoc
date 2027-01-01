# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""`restore --force` extracts over a wiki folder. Doing that while a server uses the folder would
overwrite audit.db and the pages under it, so the restore refuses until the server is stopped."""
from __future__ import annotations

import socket
from unittest.mock import patch

from typer.testing import CliRunner

from synthadoc.cli.main import app
from synthadoc.core.server_lock import hold_server_lock
from tests.cli.test_backup_cli import (
    _make_backup_zip, _make_wiki, _patch_registry_for_restore, _patch_reserved_ports,
    _patch_schedule_apply, _patch_write_registry,
)

runner = CliRunner()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wiki_on_a_free_port(tmp_path):
    """_make_wiki uses port 7070, which may be busy on the machine running the tests."""
    wiki = _make_wiki(tmp_path)
    (wiki / ".synthadoc" / "config.toml").write_text(
        f'[wiki]\ndomain = "my-wiki"\n[server]\nport = {_free_port()}\n', encoding="utf-8")
    return wiki


def _restore_over(tmp_path, *extra):
    """Back a wiki up, change it, then restore the backup over it with --force."""
    wiki = _wiki_on_a_free_port(tmp_path)
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    (wiki / "wiki" / "added-later.md").write_text("# later", encoding="utf-8")
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply():
        result = runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path),
                                     "--name", "my-wiki", "--port", "7071", "--force", *extra])
    return wiki, result


def test_force_restore_refuses_while_a_server_holds_the_wiki(tmp_path):
    wiki = _wiki_on_a_free_port(tmp_path)
    assert hold_server_lock(wiki)
    (wiki / ".synthadoc" / "audit.db").write_bytes(b"live")
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    (wiki / ".synthadoc" / "audit.db").write_bytes(b"live and newer")
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply():
        result = runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path),
                                     "--name", "my-wiki", "--port", "7071", "--force"])
    assert result.exit_code != 0
    assert "server" in result.output.lower() and "stop" in result.output.lower()
    assert (wiki / ".synthadoc" / "audit.db").read_bytes() == b"live and newer"


def test_force_restore_refuses_while_something_answers_on_the_wiki_port(tmp_path):
    wiki = _make_wiki(tmp_path)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0)); listener.listen()
    port = listener.getsockname()[1]
    cfg = wiki / ".synthadoc" / "config.toml"
    cfg.write_text(f'[wiki]\ndomain = "my-wiki"\n[server]\nport = {port}\n', encoding="utf-8")
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    try:
        with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
                _patch_schedule_apply():
            result = runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path),
                                         "--name", "my-wiki", "--port", "7071", "--force"])
    finally:
        listener.close()
    assert result.exit_code != 0
    assert str(port) in result.output


def test_force_restore_goes_ahead_when_nothing_uses_the_wiki(tmp_path):
    wiki, result = _restore_over(tmp_path)
    assert result.exit_code == 0, result.output
    assert (wiki / "wiki" / "page1.md").exists()


def test_a_restore_into_a_new_folder_does_not_look_for_a_server(tmp_path):
    wiki = _make_wiki(tmp_path)
    assert hold_server_lock(wiki)
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    out = tmp_path / "elsewhere"
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply():
        result = runner.invoke(app, ["restore", str(zip_path), "--target", str(out),
                                     "--port", "7071"])
    assert result.exit_code == 0, result.output


# ── the port check and the lock that cannot be read ──────────────────────────

def _listening_wiki(tmp_path):
    wiki = _make_wiki(tmp_path)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0)); listener.listen()
    port = listener.getsockname()[1]
    (wiki / ".synthadoc" / "config.toml").write_text(
        f'[wiki]\ndomain = "my-wiki"\n[server]\nport = {port}\n', encoding="utf-8")
    return wiki, listener, port


def _force(tmp_path, wiki, *extra):
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply():
        return runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path),
                                   "--name", "my-wiki", "--port", "7071", "--force", *extra])


def test_the_port_message_does_not_claim_a_server_is_running(tmp_path):
    wiki, listener, port = _listening_wiki(tmp_path)
    try:
        result = _force(tmp_path, wiki)
    finally:
        listener.close()
    assert result.exit_code != 0
    out = " ".join(result.output.split())
    assert f"something is answering on port {port}" in out
    assert "--skip-server-check" in out
    assert "running server holds" not in out


def test_skip_server_check_goes_past_an_unrelated_program_on_the_port(tmp_path):
    wiki, listener, port = _listening_wiki(tmp_path)
    try:
        result = _force(tmp_path, wiki, "--skip-server-check")
    finally:
        listener.close()
    assert result.exit_code == 0, result.output


def test_skip_server_check_never_goes_past_a_held_lock(tmp_path):
    wiki = _wiki_on_a_free_port(tmp_path)
    assert hold_server_lock(wiki)
    result = _force(tmp_path, wiki, "--skip-server-check")
    assert result.exit_code != 0
    assert "holds" in " ".join(result.output.split())


def test_a_lock_file_that_cannot_be_read_refuses_and_says_so(tmp_path):
    wiki = _wiki_on_a_free_port(tmp_path)
    with patch("synthadoc.core.server_lock.server_lock_status", return_value="unknown"):
        result = _force(tmp_path, wiki)
    out = " ".join(result.output.split())
    assert result.exit_code != 0
    assert "server.lock" in out and "cannot tell" in out and "--skip-server-check" in out


def test_skip_server_check_goes_past_a_lock_file_that_cannot_be_read(tmp_path):
    wiki = _wiki_on_a_free_port(tmp_path)
    with patch("synthadoc.core.server_lock.server_lock_status", return_value="unknown"):
        result = _force(tmp_path, wiki, "--skip-server-check")
    assert result.exit_code == 0, result.output


# ── restoring into the wiki's own registered folder ──────────────────────────

def _restore_registered(tmp_path, *extra):
    wiki = _wiki_on_a_free_port(tmp_path)
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    (wiki / "wiki" / "added-later.md").write_text("# later", encoding="utf-8")
    registry = {"my-wiki": {"path": str(wiki), "port": 7055}}
    with patch("synthadoc.cli.backup._read_registry", return_value=registry), \
            _patch_write_registry(), _patch_reserved_ports(), _patch_schedule_apply():
        return wiki, runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path),
                                         "--name", "my-wiki", "--port", "7071", *extra])


def test_force_restores_into_the_folder_the_wiki_is_already_registered_at(tmp_path):
    wiki, result = _restore_registered(tmp_path, "--force")
    assert result.exit_code == 0, result.output
    assert (wiki / "wiki" / "page1.md").exists()


def test_without_force_the_hint_names_force_not_only_uninstall(tmp_path):
    wiki, result = _restore_registered(tmp_path)
    out = " ".join(result.output.split())
    assert result.exit_code != 0
    assert "--force" in out


def test_a_wiki_registered_in_another_folder_is_still_refused_with_force(tmp_path):
    wiki = _wiki_on_a_free_port(tmp_path)
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    other = tmp_path / "elsewhere"; other.mkdir()
    registry = {"my-wiki": {"path": str(other), "port": 7055}}
    with patch("synthadoc.cli.backup._read_registry", return_value=registry), \
            _patch_write_registry(), _patch_reserved_ports(), _patch_schedule_apply():
        result = runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path),
                                     "--name", "my-wiki", "--port", "7071", "--force"])
    assert result.exit_code != 0


# ── warnings and the Obsidian plugin ─────────────────────────────────────────

def _restore_with_warnings(tmp_path, count):
    from synthadoc.core.backup_engine import extract_backup as real_extract
    wiki = _wiki_on_a_free_port(tmp_path)
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    out = tmp_path / "elsewhere"

    def extract_with_warnings(zp, target, name, on_warning=None):
        root = real_extract(zp, target, name)
        for i in range(count):
            on_warning(f"Could not set the mode of file{i}.md to 600: Operation not permitted.")
        return root
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply(), patch("synthadoc.cli.backup.extract_backup", extract_with_warnings):
        return runner.invoke(app, ["restore", str(zip_path), "--target", str(out), "--port", "7071"])


def test_many_mode_warnings_print_as_one_summary_line(tmp_path):
    result = _restore_with_warnings(tmp_path, 37)
    assert result.exit_code == 0, result.output
    warning_lines = [ln for ln in result.output.splitlines() if "Warning" in ln]
    assert len(warning_lines) == 1, warning_lines
    assert "37 files" in warning_lines[0]


def test_a_failing_plugin_install_is_a_warning_not_a_crash(tmp_path):
    wiki = _wiki_on_a_free_port(tmp_path)
    (wiki / ".obsidian" / "plugins" / "synthadoc").mkdir(parents=True)
    (wiki / ".obsidian" / "plugins" / "synthadoc" / "main.js").write_text("x", encoding="utf-8")
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply(), \
            patch("synthadoc.cli.plugin._install_plugin_into", side_effect=PermissionError(1, "no")):
        result = runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path / "o"),
                                     "--port", "7071"])
    assert result.exit_code == 0, result.output
    assert "plugin" in result.output.lower() and "synthadoc plugin install" in result.output


def test_the_hint_for_the_port_check_says_how_to_keep_the_port(tmp_path):
    wiki, listener, port = _listening_wiki(tmp_path)
    try:
        result = _force(tmp_path, wiki)
    finally:
        listener.close()
    assert "--port" in " ".join(result.output.split())


def _restore_a_wiki_with_the_plugin(tmp_path, install):
    wiki = _wiki_on_a_free_port(tmp_path)
    (wiki / ".obsidian" / "plugins" / "synthadoc").mkdir(parents=True)
    (wiki / ".obsidian" / "plugins" / "synthadoc" / "main.js").write_text("x", encoding="utf-8")
    zip_path = _make_backup_zip(wiki, tmp_path / "zips")
    with _patch_registry_for_restore(), _patch_write_registry(), _patch_reserved_ports(), \
            _patch_schedule_apply(), patch("synthadoc.cli.plugin._install_plugin_into", install), \
            patch("synthadoc.cli.plugin._update_community_plugins"):
        return runner.invoke(app, ["restore", str(zip_path), "--target", str(tmp_path / "o"),
                                   "--port", "7071"])


def test_the_plugin_success_lines_print_when_the_reinstall_worked(tmp_path):
    result = _restore_a_wiki_with_the_plugin(tmp_path, lambda root: ["main.js"])
    assert result.exit_code == 0, result.output
    assert "OK Obsidian plugin reinstalled" in result.output
    assert "plugin is ready" in result.output


def test_the_plugin_success_lines_do_not_print_when_the_reinstall_failed(tmp_path):
    def fail(root):
        raise PermissionError(1, "Operation not permitted")
    result = _restore_a_wiki_with_the_plugin(tmp_path, fail)
    assert result.exit_code == 0, result.output
    assert "could not reinstall the Obsidian plugin" in result.output
    assert "OK Obsidian plugin reinstalled" not in result.output
    assert "plugin is ready" not in result.output
