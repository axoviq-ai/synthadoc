---
name: docx
version: "1.0"
description: Extract text from Microsoft Word documents
entry:
  script: scripts/main.py
  class: DocxSkill
triggers:
  extensions:
    - ".docx"
  intents:
    - "word document"
    - "docx"
requires:
  - python-docx
author: axoviq.com
license: AGPL-3.0-or-later
---

# DOCX Skill

Extracts paragraph text from `.docx` files using `python-docx`.

## How to run this skill

Run this first, on its own, replacing `SOURCE` with the .docx file path:

```bash
python -X utf8 -c "import asyncio,sys; from synthadoc.skills.docx.scripts.main import DocxSkill; print(asyncio.run(DocxSkill().extract(sys.argv[1])).text)" "SOURCE"
```

Only on `ModuleNotFoundError`, install and run it again:

```bash
python -m pip install --no-deps synthadoc
python -m pip install python-docx
```

If it still fails, say why, and do not extract it another way unless the user asks.

## Standalone usage

```python
import asyncio
from synthadoc.skills.docx.scripts.main import DocxSkill

skill = DocxSkill()

async def main():
    result = await skill.extract("/path/to/document.docx")
    print(result.text)      # all paragraphs joined as plain text

asyncio.run(main())
```

## When this skill is used

- Source path ends with `.docx`
- User intent contains: `word document`, `docx`
