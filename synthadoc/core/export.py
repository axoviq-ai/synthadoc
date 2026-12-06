# synthadoc/core/export.py
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Wiki export utility — serialises a wiki to llms.txt, llms-full.txt, GraphML, JSON, or OKF.

No LLM calls are made.  This module lives in ``core/`` rather than ``agents/``
because export is a pure serialisation step that requires no language model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from synthadoc.storage.wiki import WikiStorage, WikiPage, LifecycleState, SYSTEM_PAGE_SLUGS
from synthadoc.utils import normalise_ts

_SKIP_SLUGS = SYSTEM_PAGE_SLUGS
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
EXPORT_FORMATS = frozenset({"llms.txt", "llms-full.txt", "graphml", "json", "okf"})

# OKF v0.3 status mapping: Synthadoc lifecycle → OKF spec values (draft|stable|deprecated)
_OKF_STATUS_MAP: dict[str, str] = {
    LifecycleState.ACTIVE:       "stable",
    LifecycleState.DRAFT:        "draft",
    LifecycleState.STALE:        "draft",
    LifecycleState.ARCHIVED:     "deprecated",
    LifecycleState.CONTRADICTED: "draft",
}

# OKF v0.3 type mapping: Synthadoc page type → OKF canonical type (article|reference|guide|tutorial)
_OKF_TYPE_MAP: dict[str, str] = {
    "concept":      "article",
    "event":        "article",
    "person":       "reference",
    "organization": "reference",
    "technology":   "reference",
    "location":     "reference",
    "product":      "reference",
}


@dataclass
class ExportOptions:
    format: str
    status_filter: str = "all"
    context_pack: str | None = None


class ExportAgent:
    """Serialises the wiki to one of five formats with zero LLM calls.

    Invoked via ``synthadoc export --format <fmt>`` or the Obsidian
    **Export Wiki** command.  The class name is kept for compatibility with
    existing callers; the implementation lives in ``core/`` because it is a
    pure serialisation utility, not an LLM agent.
    """

    def __init__(
        self,
        store: WikiStorage,
        wiki_root: Path,
        wiki_name: str,
        audit_db_path: Path,
        routing_path: Path,
        url_staleness_days: int = 0,
    ) -> None:
        self._store = store
        self._wiki_root = Path(wiki_root)
        self._wiki_name = wiki_name
        self._audit_db_path = Path(audit_db_path)
        self._routing_path = Path(routing_path)
        self._url_staleness_days = url_staleness_days
        self.exportable_count: "int | None" = None  # set by run(); None until run() completes

    def _filter_pages(self, status_filter: str = "all") -> "dict[str, WikiPage]":
        """Return pages that pass the generic export filter.

        Excludes SYSTEM_PAGE_SLUGS unconditionally.  When status_filter is 'all',
        includes every remaining page; otherwise includes only pages whose status
        matches exactly.  Does NOT apply the OKF-specific active+contradicted
        restriction — that lives in run().
        """
        result: dict[str, WikiPage] = {}
        for slug in self._store.list_pages():
            if slug in _SKIP_SLUGS:
                continue
            page = self._store.read_page(slug)
            if page is None:  # pragma: no cover
                continue
            if status_filter != "all" and page.status != status_filter:
                continue
            result[slug] = page
        return result

    async def run(self, opts: ExportOptions) -> "str | dict[str, str]":
        """Serialise the wiki.

        Errors propagate — callers write the result to disk or return it as
        an HTTP body and must handle failures themselves.

        After a successful call, self.exportable_count holds the number of
        pages actually exported (after all format-specific filters).
        """
        if opts.format not in EXPORT_FORMATS:
            raise ValueError(
                f"Unknown format: {opts.format!r}. Valid: {sorted(EXPORT_FORMATS)}"
            )

        pages = self._filter_pages(opts.status_filter)

        if opts.format == "llms.txt":
            self.exportable_count = len(pages)
            return self._render_llms_txt(pages)
        if opts.format == "llms-full.txt":
            self.exportable_count = len(pages)
            return self._render_llms_full_txt(pages)

        if opts.format == "okf":
            # OKF bundles are shareable artifacts — restrict to active+contradicted by default.
            # status_filter="all" means "all OKF-eligible pages", not literally all store pages.
            # Pass a specific lifecycle state (e.g. "draft") to export only those pages instead.
            if opts.status_filter == "all":
                _OKF_ELIGIBLE = {LifecycleState.ACTIVE, LifecycleState.CONTRADICTED}
                pages = {s: p for s, p in pages.items() if p.status in _OKF_ELIGIBLE}
            self.exportable_count = len(pages)
            from synthadoc.storage.log import AuditDB
            audit = AuditDB(self._audit_db_path)
            await audit.init()
            lc_events, _ = await audit.get_lifecycle_events(limit=100_000)
            return self._render_okf(pages, lc_events, url_staleness_days=self._url_staleness_days)

        # graphml and json both need routing; exportable_count is the same for both
        self.exportable_count = len(pages)
        from synthadoc.core.routing import RoutingIndex
        routing = RoutingIndex.parse(self._routing_path)

        if opts.format == "graphml":
            from synthadoc.storage.log import AuditDB
            audit = AuditDB(self._audit_db_path)
            await audit.init()
            raw_citations = await audit.list_citations(limit=100_000)
            citation_counts: dict[str, int] = {}
            for c in raw_citations:
                slug = c["page_slug"]
                citation_counts[slug] = citation_counts.get(slug, 0) + 1
            return self._render_graphml(pages, routing, citation_counts)

        # json only
        from synthadoc.storage.log import AuditDB
        audit = AuditDB(self._audit_db_path)
        await audit.init()
        citations = await audit.list_citations(limit=100_000)
        lc_events, _ = await audit.get_lifecycle_events(limit=100_000)
        cost_data = await audit.cost_summary(days=3650)
        ingest_records, _ = await audit.list_ingests(limit=100_000)
        return self._render_json(pages, citations, lc_events, cost_data, ingest_records, routing)

    def _render_llms_txt(self, pages: dict[str, WikiPage]) -> str:
        lines = [f"# {self._wiki_name}", f"> Synthadoc wiki: {self._wiki_name}", ""]

        active = {s: p for s, p in pages.items() if p.status == LifecycleState.ACTIVE}
        review = {
            s: p for s, p in pages.items()
            if p.status in (LifecycleState.CONTRADICTED, LifecycleState.STALE)
        }

        if active:
            lines.append("## Pages")
            for slug, page in sorted(active.items()):
                summary = (page.content or "").split("\n")[0][:120].strip()
                lines.append(f"- [{page.title}]({slug}): {summary}")
            lines.append("")

        if review:
            lines.append("## Needs Review")
            for slug, page in sorted(review.items()):
                reason = (
                    "contradicted" if page.status == LifecycleState.CONTRADICTED else "stale"
                )
                note = page.contradiction_note or page.unresolved_note or f"page is {reason}"
                lines.append(f"- [{page.title}]({slug}): {reason} — {note}")
            lines.append("")

        return "\n".join(lines)

    def _render_llms_full_txt(self, pages: dict[str, WikiPage]) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        active_count = sum(
            1 for p in pages.values() if p.status == LifecycleState.ACTIVE
        )
        sections = [f"# {self._wiki_name}\nGenerated: {ts} | Pages: {active_count} active\n"]

        for slug in sorted(pages):
            page = pages[slug]
            section = (
                f"\n---\n\n# {page.title}\n"
                f"Status: {page.status} | Confidence: {page.confidence}"
            )
            if page.tags:
                section += f" | Tags: {', '.join(page.tags)}"
            section += f"\n\n{page.content or ''}\n"
            sections.append(section)

        return "".join(sections)

    def _render_graphml(self, pages: dict[str, WikiPage], routing, citation_counts: dict[str, int] | None = None) -> str:
        import xml.etree.ElementTree as ET

        all_links: dict[str, list[str]] = {}
        for slug, page in pages.items():
            targets = []
            for m in _WIKILINK_RE.finditer(page.content or ""):
                target = m.group(1).strip().split("|")[0].strip()
                if target in pages and target != slug:
                    targets.append(target)
            all_links[slug] = targets

        inbound_count: dict[str, int] = {s: 0 for s in pages}
        for targets in all_links.values():
            for t in targets:
                if t in inbound_count:
                    inbound_count[t] += 1

        slug_to_branch: dict[str, str] = {}
        for branch, slugs in routing.branches.items():
            for s in slugs:
                slug_to_branch[s] = branch

        NS = "http://graphml.graphdrawing.org/graphml"
        YNS = "http://www.yworks.com/xml/graphml"
        XSI = "http://www.w3.org/2001/XMLSchema-instance"
        ET.register_namespace("y", YNS)
        root_el = ET.Element("graphml", {
            "xmlns": NS,
            "xmlns:xsi": XSI,
            "xsi:schemaLocation": f"{NS} {NS}/1.1/graphml.xsd",
        })

        def _key(kid, for_, name, typ):
            ET.SubElement(root_el, "key", {"id": kid, "for": for_,
                                           "attr.name": name, "attr.type": typ})

        _key("label",               "node", "label",               "string")
        _key("title",               "node", "title",               "string")
        _key("status",              "node", "status",              "string")
        _key("confidence",          "node", "confidence",          "string")
        _key("orphan",              "node", "orphan",              "boolean")
        _key("citation_count",      "node", "citation_count",      "int")
        _key("inbound_link_count",  "node", "inbound_link_count",  "int")
        _key("routing_branch",      "node", "routing_branch",      "string")
        _key("edge_type",           "edge", "edge_type",           "string")
        # yEd reads node labels from its own namespace key, not the standard label attribute
        ET.SubElement(root_el, "key", {"id": "yed_node", "for": "node",
                                       "yfiles.type": "nodegraphics"})

        graph_el = ET.SubElement(root_el, "graph",
                                  {"id": "wiki", "edgedefault": "directed"})

        for slug in sorted(pages):
            page = pages[slug]
            node_el = ET.SubElement(graph_el, "node", {"id": slug})

            def _data(key, val, _node=node_el):
                d = ET.SubElement(_node, "data", {"key": key})
                d.text = str(val)

            _data("label", page.title)
            _data("title", page.title)
            _data("status", page.status)
            _data("confidence", page.confidence or "")
            _data("orphan", "true" if page.orphan else "false")
            _data("citation_count", str((citation_counts or {}).get(slug, 0)))
            _data("inbound_link_count", str(inbound_count.get(slug, 0)))
            _data("routing_branch", slug_to_branch.get(slug, ""))
            yed_data = ET.SubElement(node_el, "data", {"key": "yed_node"})
            sn = ET.SubElement(yed_data, f"{{{YNS}}}ShapeNode")
            ET.SubElement(sn, f"{{{YNS}}}NodeLabel").text = page.title

        edge_id = 0
        for slug in sorted(all_links):
            seen: set[str] = set()
            for target in all_links[slug]:
                if target not in seen:
                    edge_el = ET.SubElement(graph_el, "edge", {
                        "id": f"e{edge_id}", "source": slug, "target": target,
                    })
                    d = ET.SubElement(edge_el, "data", {"key": "edge_type"})
                    d.text = "wikilink"
                    edge_id += 1
                    seen.add(target)

        ET.indent(root_el, space="  ")
        return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
            root_el, encoding="unicode"
        )

    def _render_json(
        self,
        pages: dict[str, WikiPage],
        citations: list[dict],
        lc_events: list[dict],
        cost_data: dict,
        ingest_records: list[dict],
        routing,
    ) -> str:
        import json as _json

        citations_by_slug: dict[str, list[dict]] = {}
        for c in citations:
            citations_by_slug.setdefault(c["page_slug"], []).append({  # pragma: no cover
                "source_file": c["source_file"],
                "source_lines": [c["line_start"], c["line_end"]],
                "claim_excerpt": c.get("claim_excerpt", ""),
            })

        ingest_cost_by_slug: dict[str, float] = {}
        ingest_tokens_by_slug: dict[str, int] = {}
        for r in ingest_records:
            slug = r["wiki_page"]
            ingest_cost_by_slug[slug] = ingest_cost_by_slug.get(slug, 0.0) + (r["cost_usd"] or 0.0)
            ingest_tokens_by_slug[slug] = ingest_tokens_by_slug.get(slug, 0) + (r["tokens"] or 0)

        events_by_slug: dict[str, list[dict]] = {}
        for e in lc_events:
            events_by_slug.setdefault(e["slug"], []).append({  # pragma: no cover
                "from": e.get("from_state"),
                "to": e["to_state"],
                "ts": e.get("timestamp", ""),
                "triggered_by": e.get("triggered_by", ""),
                "reason": e.get("reason", ""),
            })

        branch_memberships = []
        for branch, slugs in routing.branches.items():
            for slug in slugs:
                if slug in pages:
                    branch_memberships.append({"slug": slug, "branch": branch})

        output: dict = {
            "wiki": self._wiki_name,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "total_compilation_cost_usd": cost_data.get("total_cost_usd", 0.0),
            "page_count": len(pages),
            "routing": {"branch_memberships": branch_memberships},
            "pages": [],
        }

        for slug in sorted(pages):
            page = pages[slug]
            output["pages"].append({
                "slug": slug,
                "title": page.title,
                "status": page.status,
                "confidence": page.confidence,
                "tags": page.tags or [],
                "categories": page.categories or [],
                "aliases": page.aliases or [],
                "orphan": page.orphan,
                "created": str(page.created) if page.created is not None else None,
                "sources": [
                    {
                        "file": s.file, "hash": s.hash,
                        "size": s.size,
                        "ingested": str(s.ingested) if s.ingested is not None else None,
                    }
                    for s in (page.sources or [])
                ],
                "content": page.content or "",
                "claims": citations_by_slug.get(slug, []),
                "lifecycle_history": events_by_slug.get(slug, []),
                "lint_warnings": page.lint_warnings or [],
                "ingest_cost_usd": round(ingest_cost_by_slug.get(slug, 0.0), 6),
                "ingest_tokens": ingest_tokens_by_slug.get(slug, 0),
            })

        return _json.dumps(output, ensure_ascii=False, indent=2)

    # ── OKF v0.3 export ───────────────────────────────────────────────────────

    def _render_okf(
        self,
        pages: dict[str, WikiPage],
        lc_events: list[dict],
        *,
        url_staleness_days: int = 0,
    ) -> dict[str, str]:
        import yaml as _yaml
        from synthadoc.storage.wiki import is_url

        slug_to_title = {slug: page.title for slug, page in pages.items()}

        # slug → latest timestamp of a "→ active" transition (for the verified field)
        _verified_at: dict[str, str] = {}
        for e in lc_events:
            if e.get("to_state") == LifecycleState.ACTIVE and e.get("timestamp"):
                _slug = e.get("slug", "")
                if e["timestamp"] > _verified_at.get(_slug, ""):
                    _verified_at[_slug] = e["timestamp"]

        files: dict[str, str] = {}

        for slug, page in sorted(pages.items()):
            _ts = normalise_ts(page.updated or (str(page.created) if page.created else ""))
            fm: dict = {
                "type": _OKF_TYPE_MAP.get(page.type or "", "article"),
                "title": page.title,
                "description": _first_sentence(page.content or ""),
                "tags": list(page.tags) if page.tags else [],
            }
            if _ts:
                fm["generated"] = {"by": "synthadoc/ingest-pipeline", "at": _ts}
            fm["status"] = _OKF_STATUS_MAP.get(page.status, "draft")
            fm["synthadoc_lifecycle"] = page.status
            fm["confidence"] = page.confidence or ""

            url_sources = [s for s in (page.sources or []) if is_url(s.file)]
            resource = page.resource or (url_sources[0].file if url_sources else None)
            if resource:
                fm["resource"] = resource

            if url_sources:
                fm["sources"] = [
                    {"id": f"src-{i}", "resource": s.file,
                     **({"last_modified": normalise_ts(str(s.ingested))} if s.ingested else {})}
                    for i, s in enumerate(url_sources)
                ]

            verified_ts = _verified_at.get(slug)
            if verified_ts:
                fm["verified"] = {"by": "process:synthadoc-lint", "at": normalise_ts(verified_ts)}

            if url_staleness_days > 0 and url_sources and url_sources[0].ingested:
                from datetime import timedelta
                try:
                    ingested_dt = datetime.fromisoformat(str(url_sources[0].ingested))
                    if ingested_dt.tzinfo is None:
                        ingested_dt = ingested_dt.replace(tzinfo=timezone.utc)
                    fm["stale_after"] = (
                        ingested_dt + timedelta(days=url_staleness_days)
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
                except (ValueError, TypeError):
                    pass

            if page.status == LifecycleState.ARCHIVED and page.superseded_by and page.superseded_by in pages:
                fm["superseded_by"] = f"{page.superseded_by}.md"

            fm = {k: v for k, v in fm.items() if v not in ("", [], None)}

            body = _rewrite_wikilinks(page.content or "", slug_to_title)
            if page.contradiction_note:
                note = _rewrite_wikilinks(page.contradiction_note, slug_to_title)
                body += f"\n\n> **Contradiction:** {note}"
            raw = _yaml.dump(fm, default_flow_style=False, allow_unicode=True)
            files[f"wiki/{slug}.md"] = f"---\n{raw}---\n\n{body}\n"

        files["index.md"] = self._render_okf_index(pages)

        if lc_events:
            files["log.md"] = self._render_okf_log(lc_events)

        return files

    def _render_okf_index(self, pages: dict[str, WikiPage]) -> str:
        import yaml as _yaml
        from synthadoc.cli._wiki import extract_purpose_summary

        fm: dict = {"okf_version": "0.3", "title": self._wiki_name}
        description = _first_sentence(extract_purpose_summary(self._wiki_root))
        if description:
            fm["description"] = description
        fm = {k: v for k, v in fm.items() if v not in ("", [], None)}
        lines = [
            "---",
            _yaml.dump(fm, default_flow_style=False, allow_unicode=True).rstrip(),
            "---",
            "",
            f"# {self._wiki_name}",
            "",
        ]
        by_type: dict[str, list[tuple[str, WikiPage]]] = {}
        for slug, page in sorted(pages.items()):
            t = _OKF_TYPE_MAP.get(page.type or "", "article")
            by_type.setdefault(t, []).append((slug, page))

        for type_name in sorted(by_type):
            lines.append(f"## {type_name}")
            for slug, page in by_type[type_name]:
                desc = _first_sentence(page.content or "")
                lines.append(f"- [{page.title}](wiki/{slug}.md) — {desc}")
            lines.append("")

        return "\n".join(lines)

    def _render_okf_log(self, lc_events: list[dict]) -> str:
        from collections import defaultdict

        lines = [
            f"# {self._wiki_name} — Change Log",
            "",
        ]
        by_date: dict[str, list[str]] = defaultdict(list)
        for e in sorted(lc_events, key=lambda x: x.get("timestamp", ""), reverse=True):
            date = str(e.get("timestamp", ""))[:10]
            slug = e.get("slug", "?")
            to_state = e.get("to_state", "?")
            reason = e.get("reason", "")
            entry = f"- `{slug}` → {to_state}"
            if reason:
                entry += f" ({reason})"
            by_date[date].append(entry)

        for date in sorted(by_date.keys(), reverse=True):
            lines.append(f"## {date}")
            lines.extend(by_date[date])
            lines.append("")

        return "\n".join(lines)


_CITATION_RE = re.compile(r"\^\[[^\]]*\]")


_HR_PATTERNS = frozenset({"---", "***", "___", "- - -", "* * *", "_ _ _"})
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_EMPHASIS_RE = re.compile(r"\*\*|__|`")


def _first_sentence(text: str) -> str:
    text = text.strip()
    text = _HTML_COMMENT_RE.sub("", text)      # strip <!-- synthadoc:scaffold --> etc.
    lines = [
        ln for ln in text.splitlines()
        if ln.strip() and not ln.strip().startswith("#") and ln.strip() not in _HR_PATTERNS
    ]
    flat = " ".join(lines[:3])
    flat = _CITATION_RE.sub("", flat)          # strip ^[...] citation markers
    flat = _WIKILINK_RE.sub(                   # strip [[wikilinks]] → display text only
        lambda m: m.group(1).split("|", 1)[-1].strip(), flat
    )
    flat = _MD_EMPHASIS_RE.sub("", flat)       # strip **bold**/__italic__/`code` markers
    flat = " ".join(flat.split())              # collapse extra whitespace
    m = re.search(r"(.+?\.)\s", flat)
    if m:
        return m.group(1).strip()
    return flat[:120].strip()


def _rewrite_wikilinks(content: str, slug_to_title: dict[str, str]) -> str:
    def _replace(m: re.Match) -> str:
        inner = m.group(1).strip()
        if "|" in inner:
            slug, display = inner.split("|", 1)
            slug = slug.strip()
            display = display.strip()
        else:
            slug = inner
            display = slug_to_title.get(slug, slug)
        return f"[{display}]({slug}.md)"
    return _WIKILINK_RE.sub(_replace, content)
