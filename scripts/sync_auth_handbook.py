# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Keep the generated tables in docs/auth-handbook.md in step with the code.

The role and scope tables are written from ``synthadoc.auth.keys.ROLE_SCOPES`` and
``synthadoc.auth.scope_map``, so the handbook cannot drift from what the server enforces. The
text between the ``<!-- generated:NAME -->`` markers is replaced; nothing else is touched.

    python scripts/sync_auth_handbook.py          # rewrite the tables
    python scripts/sync_auth_handbook.py --check  # exit 1 if the file is out of date (CI, tests)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from synthadoc.auth import scope_map  # noqa: E402
from synthadoc.auth.keys import ROLE_SCOPES, SCOPES  # noqa: E402

HANDBOOK = REPO / "docs" / "auth-handbook.md"

# What a scope allows, in plain words. Every scope in the code must have a line (a test checks).
SCOPE_TEXT = {
    "read": "ask questions, read pages, the graph and lint reports, and see their own chat sessions",
    "write": "ingest sources (without `--force`; forcing needs `operate`) and follow their own ingest jobs, and read the staged pages waiting for review",
    "operate": ("run lint, scaffold and the maintenance workflows, change page lifecycle, "
                "promote or discard staged pages, retract, export, and see, retry or delete any job"),
    "admin": ("read the audit log and costs, change the staging policy and routing, "
              "schedule jobs from chat, see every wiki's state, and stop the server"),
}


def _blocks() -> dict[str, str]:
    return {"roles": render_roles(), "scopes": render_scopes()}


def render_roles() -> str:
    rows = ["| Role | Scopes held | What it adds |", "|---|---|---|"]
    previous: set[str] = set()
    for role, scopes in ROLE_SCOPES.items():
        added = [s for s in scopes if s not in previous]
        text = "; ".join(SCOPE_TEXT[s] for s in added)
        rows.append(f"| **{role}** | {', '.join(f'`{s}`' for s in scopes)} | "
                    f"{'Everything the role before it can do, plus: ' if previous else ''}{text} |")
        previous = set(scopes)
    return "\n".join(rows)


def render_scopes() -> str:
    by_scope: dict[str, list[str]] = {s: [] for s in SCOPES}
    for (method, path), scope in scope_map.ROUTE_SCOPES.items():
        by_scope[scope].append(f"{method} {path}")
    for (method, path), scope in scope_map.MOUNT_SCOPES.items():
        by_scope[scope].append(f"{method} {path}")
    tools = {s: sorted(t for t, v in scope_map.TOOL_SCOPES.items() if v == s) for s in SCOPES}
    actions = {s: sorted(a for a, v in scope_map.ACTION_SCOPES.items() if v == s) for s in SCOPES}
    flows = {s: sorted(w for w, v in scope_map.WORKFLOW_SCOPES.items() if s == "operate") for s in SCOPES}
    out = ["| Scope | Held by | HTTP routes | MCP tools | Chat actions | Workflows |",
           "|---|---|---|---|---|---|"]
    for scope in SCOPES:
        holders = ", ".join(r for r, s in ROLE_SCOPES.items() if scope in s)
        out.append(f"| `{scope}` | {holders} | {len(by_scope[scope])} | {len(tools[scope])} | "
                   f"{len(actions[scope])} | {len(flows[scope])} |")
    out.append("")
    for scope in SCOPES:
        out.append(f"<details><summary><code>{scope}</code> in full</summary>\n")
        out.append("**HTTP routes:** " + ", ".join(f"`{r}`" for r in sorted(by_scope[scope])) + "\n")
        if tools[scope]:
            out.append("**MCP tools:** " + ", ".join(f"`{t}`" for t in tools[scope]) + "\n")
        if actions[scope]:
            out.append("**Chat actions:** " + ", ".join(f"`{a}`" for a in actions[scope]) + "\n")
        if flows[scope]:
            out.append("**Workflows:** " + ", ".join(f"`{w}`" for w in flows[scope]) + "\n")
        out.append("</details>\n")
    return "\n".join(out).rstrip()


def apply(text: str) -> str:
    """*text* with every generated block replaced by the current rendering."""
    for name, body in _blocks().items():
        pattern = re.compile(rf"(<!-- generated:{name} -->\n).*?(\n<!-- /generated:{name} -->)", re.S)
        if not pattern.search(text):
            raise SystemExit(f"{HANDBOOK.name}: missing the generated:{name} markers")
        text = pattern.sub(lambda m: m.group(1) + body + m.group(2), text)
    return text


def main(argv: list[str]) -> int:
    current = HANDBOOK.read_text(encoding="utf-8")
    updated = apply(current)
    if "--check" in argv:
        if updated != current:
            print("docs/auth-handbook.md is out of date: run python scripts/sync_auth_handbook.py")
            return 1
        return 0
    if updated != current:
        HANDBOOK.write_text(updated, encoding="utf-8")
        print("docs/auth-handbook.md updated")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
