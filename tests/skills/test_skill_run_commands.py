# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Each SKILL.md tells an agent how to run the skill's own code; that command must work."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "synthadoc" / "skills"
RUNNABLE = ["docx", "markdown", "pdf", "pptx", "session", "url", "web_search", "xlsx", "youtube"]


def _text(name):
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


def _command(name):
    section = _text(name).split("## How to run this skill", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", section, re.S).group(1)
    argv = shlex.split(block)
    assert argv[:4] == ["python", "-X", "utf8", "-c"] and len(argv) == 6, argv
    return [sys.executable, *argv[1:5]]


def _run(name, source, cwd):
    return subprocess.run([*_command(name), str(source)], cwd=cwd, capture_output=True,
                          encoding="utf-8", timeout=60)


@pytest.mark.parametrize("name", RUNNABLE)
def test_every_runnable_skill_says_how_to_install_and_run(name):
    text = _text(name)
    assert "python -m pip install --no-deps synthadoc" in text
    assert "do not extract it another way" in text
    code = _command(name)[-1]
    compile(code, name, "exec")
    assert f"synthadoc.skills.{name}.scripts.main import" in code


def test_the_image_skill_says_it_cannot_be_run_this_way():
    text = _text("image")
    assert "## How to run this skill" not in text and "vision-capable provider" in text


def test_commands_work_on_real_files(tmp_path):
    import docx
    import openpyxl
    import pptx

    (tmp_path / "a note.md").write_text("code MARIGOLD", encoding="utf-8")
    d = docx.Document()
    d.add_paragraph("code PERIWINKLE")
    d.save(tmp_path / "it's.docx")                    # a quote in a name must not break it
    wb = openpyxl.Workbook()
    wb.active.append(["code", "SAFFRON"])
    wb.save(tmp_path / "t.xlsx")
    pr = pptx.Presentation()
    pr.slides.add_slide(pr.slide_layouts[5]).shapes.title.text = "code JUNIPER"
    pr.save(tmp_path / "t.pptx")
    turns = [("user", "What is the code for this release, and why?"),
             ("assistant", "The code is CLOVER. " + "It was chosen for this test. " * 8)]
    (tmp_path / "s.jsonl").write_text("\n".join(json.dumps(
        {"type": r, "message": {"role": r, "content": t}}) for r, t in turns), encoding="utf-8")
    for name, source, expected in [
            ("markdown", "a note.md", "MARIGOLD"), ("docx", "it's.docx", "PERIWINKLE"),
            ("xlsx", "t.xlsx", "SAFFRON"), ("pptx", "t.pptx", "JUNIPER"),
            ("session", "s.jsonl", "CLOVER")]:
        done = _run(name, source, tmp_path)
        assert done.returncode == 0 and expected in done.stdout, (name, done.stderr[-300:])


def test_web_search_without_a_key_says_so(tmp_path, monkeypatch):
    pytest.importorskip("tavily")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    done = _run("web_search", "search for: anything", tmp_path)
    assert done.returncode != 0 and "TAVILY_API_KEY" in done.stderr
