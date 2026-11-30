---
name: markdown
version: "1.0"
description: Ingest Markdown and plain text files
entry:
  script: scripts/main.py
  class: MarkdownSkill
triggers:
  extensions:
    - ".md"
    - ".txt"
  intents:
    - "markdown"
    - "text file"
    - "notes"
requires: []
author: axoviq.com
license: AGPL-3.0-or-later
---

# Markdown Skill

Reads a Markdown or plain text file and returns its content verbatim.

## How to run this skill

Use the skill's own code. **Run this command first, on its own**, replacing `SOURCE`
with the .md or .txt file path:

```bash
python -X utf8 -c "import asyncio,sys; from synthadoc.skills.markdown.scripts.main import MarkdownSkill; print(asyncio.run(MarkdownSkill().extract(sys.argv[1])).text)" "SOURCE"
```

**Only if it fails with `ModuleNotFoundError`**, install what is missing and run it again.
The skill needs the Synthadoc package for its shared code, without Synthadoc's server or
dependencies:

```
python -m pip install --no-deps synthadoc
```

If it still fails, tell the user why and do not extract it another way unless they ask:
an answer produced by other code looks the same but is not this skill's.

## Setup

No external dependencies — uses only the Python standard library.

## Standalone usage

```python
import asyncio
from synthadoc.skills.markdown.scripts.main import MarkdownSkill

skill = MarkdownSkill()

async def main():
    result = await skill.extract("/path/to/notes.md")
    print(result.text)      # file contents verbatim

asyncio.run(main())
```

## When this skill is used

- Source path ends with `.md` or `.txt`
- User intent contains: `markdown`, `text file`, `notes`
