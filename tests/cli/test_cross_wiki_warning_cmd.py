# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The CLI shows why a cross-wiki peer was left out (not linked, refused), not only "offline"."""
from __future__ import annotations

from unittest.mock import patch

from synthadoc.cli.main import app  # noqa: F401  (loads the command modules in order)
from synthadoc.cli import query as query_mod

WARNING = "ai: not linked; run: synthadoc cross-wiki link coord ai"


def test_the_streamed_result_prints_the_routing_warning(capsys):
    events = [("token", {"text": "an answer"}),
              ("done", {"knowledge_gap": False, "cross_wiki_offline": [], "routing_warning": WARNING})]
    with patch.object(query_mod, "get_stream", return_value=iter(events)):
        query_mod._stream_cross_wiki_query("coord", "q")
    out = capsys.readouterr().out
    assert "an answer" in out and WARNING in out


def test_a_streamed_result_without_a_warning_prints_none(capsys):
    events = [("token", {"text": "an answer"}), ("done", {"knowledge_gap": False})]
    with patch.object(query_mod, "get_stream", return_value=iter(events)):
        query_mod._stream_cross_wiki_query("coord", "q")
    assert "not linked" not in capsys.readouterr().out


def test_the_json_result_prints_the_routing_warning(capsys):
    query_mod.print_cross_wiki_result({"answer": "an answer", "routing_warning": WARNING}, "coord")
    assert WARNING in capsys.readouterr().out
