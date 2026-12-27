# Copyright (c) 2026 William Johnason / axoviq.com
from __future__ import annotations
import re
from pathlib import Path

from synthadoc.utils import atomic_write_text

_BRANCH_RE = re.compile(r"^##\s+(.+)$")
_SLUG_RE = re.compile(r"^\s*-\s*\[\[([^\]]+)\]\]")


class RoutingIndex:
    def __init__(self, branches: dict[str, list[str]]) -> None:
        self.branches = branches

    @classmethod
    def parse(cls, path: Path) -> "RoutingIndex":
        if not path.exists():
            return cls({})
        branches: dict[str, list[str]] = {}
        current: str | None = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if m := _BRANCH_RE.match(line):
                current = m.group(1).strip()
                branches.setdefault(current, [])  # type: ignore[arg-type]
            elif current and (m := _SLUG_RE.match(line)):
                branches[current].append(m.group(1).strip())
        return cls(branches)

    @classmethod
    def from_index_md(cls, index_path: Path) -> "RoutingIndex":
        """Build a RoutingIndex from an index.md branch/slug structure."""
        _slug_re = re.compile(r"-\s*\[\[([^\]]+)\]\]")
        branches: dict[str, list[str]] = {}
        current: str | None = None
        for line in index_path.read_text(encoding="utf-8").splitlines():
            if m := _BRANCH_RE.match(line):
                name = m.group(1).strip()
                if name not in ("Index", "Recently Added"):
                    current = name
                    branches.setdefault(name, [])
                else:
                    current = None
            elif current:
                for m2 in _slug_re.finditer(line):
                    branches[current].append(m2.group(1).strip())
        return cls(branches)

    def validate(self, existing_slugs: set[str]) -> list[tuple[str, str]]:
        """Return (branch, slug) pairs that are dangling or duplicated across branches."""
        dangling = []
        seen: dict[str, str] = {}  # slug -> first branch that claimed it
        for branch, slugs in self.branches.items():
            for slug in slugs:
                if slug not in existing_slugs:
                    dangling.append((branch, slug))
                elif slug in seen:
                    dangling.append((branch, f"{slug} (duplicate — also in '{seen[slug]}')"))
                else:
                    seen[slug] = branch
        return dangling

    def clean(self, existing_slugs: set[str]) -> list[tuple[str, str]]:
        removed = []
        for branch in list(self.branches):
            kept = []
            for slug in self.branches[branch]:
                if slug in existing_slugs:
                    kept.append(slug)
                else:
                    removed.append((branch, slug))
            self.branches[branch] = kept
        return removed

    def add_slug(self, slug: str, branch: str) -> None:
        self.branches.setdefault(branch, [])
        if slug not in self.branches[branch]:
            self.branches[branch].append(slug)

    def slugs_for_branches(self, branch_names: list[str]) -> list[str]:
        result = []
        for b in branch_names:
            result.extend(self.branches.get(b, []))
        return result

    def unassigned_slugs(self, index_path: Path) -> list[str]:
        """Return slugs listed in index.md but not assigned to any ROUTING.md branch.

        Includes "Recently Added", where ingest and promote list new pages; that
        heading is not a branch, so only entries whose page still exists count.
        """
        if not index_path.exists():
            return []
        from_index = RoutingIndex.from_index_md(index_path)
        assigned = {slug for slugs in self.branches.values() for slug in slugs}
        all_index = {slug for slugs in from_index.branches.values() for slug in slugs}
        recent = False
        for line in index_path.read_text(encoding="utf-8").splitlines():
            if m := _BRANCH_RE.match(line):
                recent = m.group(1).strip() == "Recently Added"
            elif recent:
                for target in re.findall(r"-\s*\[\[([^\]|]+)", line):
                    slug = target.strip()
                    if (index_path.parent / f"{slug}.md").is_file():
                        all_index.add(slug)
        return sorted(all_index - assigned)

    def save(self, path: Path) -> None:
        lines = []
        for branch, slugs in self.branches.items():
            lines.append(f"## {branch}")
            for slug in slugs:
                lines.append(f"- [[{slug}]]")
            lines.append("")
        atomic_write_text(path, "\n".join(lines))
