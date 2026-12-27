# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""A promoted page gets a ROUTING.md branch, as a directly written page does (#681)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from synthadoc.core.routing import RoutingIndex
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
ROUTING = "## Routine\n- [[old-page]]\n\n## Policy\n"


def _page(title):
    return (f"---\ntitle: {title}\ntags: [rates]\nconfidence: medium\n"
            f"created: '2026-12-12T18:50:33'\nstatus: draft\nsources: []\n---\n# {title}\n\nText.\n")


class _Model:
    """Answers every branch question with *answer*; *during* runs while it 'thinks'."""
    def __init__(self):
        self.answer, self.prompts, self.during = "Policy", [], None

    async def complete(self, messages, **_kwargs):
        self.prompts.append(messages[0].content)
        if self.during:
            self.during()
        return SimpleNamespace(text=self.answer)


@pytest.fixture
def model(monkeypatch):
    model = _Model()
    monkeypatch.setattr("synthadoc.core.orchestrator.make_provider", lambda *a, **k: model)

    async def nothing(*_args, **_kwargs):
        return None
    for name in ("refresh_overview", "link_promoted_pages"):
        monkeypatch.setattr(f"synthadoc.core.orchestrator.Orchestrator.{name}", nothing)
    return model


@pytest.fixture
def client(tmp_wiki, tmp_path_factory, monkeypatch, model):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as c:
        yield c


def _stage(wiki, slug):
    folder = wiki / "wiki" / "candidates"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{slug}.md").write_text(_page(slug.title()), encoding="utf-8")


def _routing(wiki, text=ROUTING):
    (wiki / "ROUTING.md").write_text(text, encoding="utf-8")


def _branches(wiki):
    return RoutingIndex.parse(wiki / "ROUTING.md").branches


def test_promote_puts_the_page_in_the_branch_the_model_picks(client, tmp_wiki, model):
    _routing(tmp_wiki)
    _stage(tmp_wiki, "rate-hold")
    assert client.post("/candidates/rate-hold/promote").status_code == 200
    assert _branches(tmp_wiki) == {"Routine": ["old-page"], "Policy": ["rate-hold"]}
    assert "Title: Rate-Hold" in model.prompts[0] and "Tags: rates" in model.prompts[0]


def test_promote_all_gives_every_new_page_a_branch(client, tmp_wiki):
    _routing(tmp_wiki)
    _stage(tmp_wiki, "alpha")
    _stage(tmp_wiki, "beta")
    assert client.post("/candidates/promote-all").status_code == 200
    assert _branches(tmp_wiki)["Policy"] == ["alpha", "beta"]


@pytest.mark.parametrize("route", ["/candidates/old-page/promote", "/candidates/promote-all"])
def test_promoting_an_update_leaves_routing_alone(client, tmp_wiki, model, route):
    _routing(tmp_wiki)
    (tmp_wiki / "wiki" / "old-page.md").write_text(_page("Old"), encoding="utf-8")
    _stage(tmp_wiki, "old-page")
    assert client.post(route).status_code == 200
    assert (tmp_wiki / "ROUTING.md").read_text(encoding="utf-8") == ROUTING
    assert model.prompts == []


def test_a_page_already_listed_is_not_listed_twice(client, tmp_wiki, model):
    _routing(tmp_wiki)
    _stage(tmp_wiki, "old-page")          # listed in ROUTING.md, page file removed since
    assert client.post("/candidates/old-page/promote").status_code == 200
    assert _branches(tmp_wiki) == {"Routine": ["old-page"], "Policy": []}
    assert model.prompts == []


@pytest.mark.parametrize("routing", [None, "# no branches yet\n"])
def test_without_branches_nothing_is_written_or_asked(client, tmp_wiki, model, routing):
    path = tmp_wiki / "ROUTING.md"
    path.unlink(missing_ok=True)
    if routing:
        _routing(tmp_wiki, routing)
    _stage(tmp_wiki, "rate-hold")
    assert client.post("/candidates/rate-hold/promote").status_code == 200
    assert (path.read_text(encoding="utf-8") if path.exists() else None) == routing
    assert model.prompts == []


def test_an_entry_added_while_the_model_answers_is_kept(client, tmp_wiki, model):
    _routing(tmp_wiki)
    model.during = lambda: _routing(tmp_wiki, ROUTING + "- [[meanwhile]]\n")
    _stage(tmp_wiki, "rate-hold")
    client.post("/candidates/rate-hold/promote")
    assert _branches(tmp_wiki)["Policy"] == ["meanwhile", "rate-hold"]


def test_a_model_that_cannot_be_built_does_not_fail_the_promote(client, tmp_wiki, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no API key")
    monkeypatch.setattr("synthadoc.core.orchestrator.make_provider", broken)
    _routing(tmp_wiki)
    _stage(tmp_wiki, "rate-hold")
    assert client.post("/candidates/rate-hold/promote").status_code == 200
    assert (tmp_wiki / "wiki" / "rate-hold.md").exists()
