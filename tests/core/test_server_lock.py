# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A running server holds a lock on .synthadoc/server.lock, so `restore --force` can tell that a
wiki is in use. The operating system drops the lock when the process ends, however it ends, so
a crash can never leave a wiki that looks busy."""
from __future__ import annotations

import subprocess
import sys
import textwrap
import zipfile

import pytest

from synthadoc.core.server_lock import hold_server_lock, server_lock_is_held

HOLDER = textwrap.dedent("""
    import sys, time
    from pathlib import Path
    from synthadoc.core.server_lock import hold_server_lock
    assert hold_server_lock(Path(sys.argv[1]))
    print("held", flush=True)
    time.sleep(60)
""")


def _wiki(tmp_path):
    (tmp_path / ".synthadoc").mkdir()
    return tmp_path


def _start_holder(wiki):
    proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(wiki)],
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    return proc


def test_a_wiki_nobody_serves_is_not_held(tmp_path):
    assert server_lock_is_held(_wiki(tmp_path)) is False


def test_a_wiki_without_a_synthadoc_folder_is_not_held(tmp_path):
    assert server_lock_is_held(tmp_path) is False


def test_checking_does_not_keep_the_lock(tmp_path):
    wiki = _wiki(tmp_path)
    assert server_lock_is_held(wiki) is False
    assert server_lock_is_held(wiki) is False


def test_a_second_server_on_the_same_wiki_does_not_get_the_lock(tmp_path):
    wiki = _wiki(tmp_path)
    proc = _start_holder(wiki)
    try:
        assert hold_server_lock(wiki) is False
    finally:
        proc.kill(); proc.wait()


def test_a_serving_process_holds_the_lock(tmp_path):
    wiki = _wiki(tmp_path)
    proc = _start_holder(wiki)
    try:
        assert server_lock_is_held(wiki) is True
    finally:
        proc.kill(); proc.wait()


def test_the_lock_is_gone_when_the_server_is_killed(tmp_path):
    wiki = _wiki(tmp_path)
    proc = _start_holder(wiki)
    proc.kill(); proc.wait()           # no clean shutdown, as with kill -9 or a container kill
    assert server_lock_is_held(wiki) is False


def test_the_lock_file_is_not_part_of_a_backup(tmp_path):
    from synthadoc.core.backup_engine import create_backup
    wiki = _wiki(tmp_path)
    (wiki / "wiki").mkdir()
    (wiki / ".synthadoc" / "config.toml").write_text("[server]\nport = 1\n", encoding="utf-8")
    assert hold_server_lock(wiki)
    z = create_backup(wiki, tmp_path / "out", "w", "1.0.0", 1, "4")
    assert not [n for n in zipfile.ZipFile(z).namelist() if "server.lock" in n]
