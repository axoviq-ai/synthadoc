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
