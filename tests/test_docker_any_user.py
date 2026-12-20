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


def test_the_guide_warns_a_shared_host_about_who_can_read_the_wiki():
    guide = (Path(__file__).resolve().parents[1] / "docs" / "docker-deploy.md").read_text(encoding="utf-8")
    note = guide[guide.index("Who else on a shared Linux host"):]
    assert "chmod 700" in note[:1500] and "uid 1000" in note[:1500] and "docker` group" in note[:2000]


def _guide() -> str:
    return (Path(__file__).resolve().parents[1] / "docs" / "docker-deploy.md").read_text(encoding="utf-8")


def test_the_shared_host_note_covers_the_open_loopback_port():
    note = _guide()[_guide().index("Who else on a shared Linux host"):]
    assert "The port." in note[:3000] and "[auth] enforce = true" in note[:3000]


def test_the_guide_says_rootless_docker_and_podman_were_run_and_what_to_expect():
    guide = _guide()
    section = " ".join(guide[guide.index("**Rootless Docker and Podman.**"):][:1200].split())
    assert "have not been run" not in section and "were run against this image" in section
    assert "ERR-WIKI-002" in guide[guide.index("**Docker created the folder for you.**"):][:900]


def test_the_handbook_does_not_tie_docker_exec_to_uid_1000():
    handbook = (Path(__file__).resolve().parents[1] / "docs" / "auth-handbook.md").read_text(encoding="utf-8")
    row = handbook[handbook.index("| The local admin key file |"):][:900]
    assert "Owned by uid 1000, the server's user" not in row and "`--user`" in row


def test_the_guide_explains_the_degraded_health_answer_and_the_podman_health_command():
    guide = _guide()
    section = " ".join(guide[guide.index("### Health check"):][:3600].split())
    assert '"status": "degraded"' in section and "secret folder" in section
    assert "restart the container" in section and "synthadoc stop" in section     # the fix needs a restart
    assert "systemd" in section and "podman build --format docker" in section
    assert '--health-cmd "python /usr/local/bin/synthadoc-healthcheck.py"' in section
    assert "synthadoc-healthcheck.py" in DOCKERFILE        # the command the guide names is the image's own


def test_the_guide_does_not_tell_everyone_to_name_a_user_for_docker_exec():
    guide = _guide()
    line = guide[guide.index("**Run key commands as the server's user.**"):][:600]
    assert "plain `docker exec" in line and "already is" in line
