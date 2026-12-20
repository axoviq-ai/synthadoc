# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The image must run as any user id, because on a Linux host a bind mount is writable only by
its owner and the documented fix is ``docker run --user $(id -u):$(id -g)``. Such a user has no
/etc/passwd entry, so Docker sets HOME=/ unless the image sets it, and a private home makes the
installed packages unreachable. Checked on the real image by hand; these pin the lines."""
import re
from pathlib import Path

DOCKERFILE = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")


def test_home_is_set_so_another_user_id_finds_the_packages():
    assert re.search(r"(?m)^ENV HOME=/home/synthadoc$", DOCKERFILE)


def test_the_installed_files_are_readable_and_the_home_is_writable_by_any_user():
    assert re.search(r"chmod -R a\+rX /home/synthadoc/\.local", DOCKERFILE)
    assert re.search(r"chmod 1777 /home/synthadoc", DOCKERFILE)


def test_the_state_folder_is_writable_by_any_user_but_not_replaceable():
    assert re.search(r"mkdir /state .*chmod 1777 /state", DOCKERFILE)


def test_the_guide_tells_a_non_1000_linux_user_what_to_do_at_the_install_step():
    guide = (Path(__file__).resolve().parents[1] / "docs" / "docker-deploy.md").read_text(encoding="utf-8")
    step2 = guide.index("### Step 2")
    assert "--user $(id -u):$(id -g)" in guide[step2:step2 + 4000]
