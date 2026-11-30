---
name: xlsx
version: "1.0"
description: Extract data from Excel and CSV files
entry:
  script: scripts/main.py
  class: XlsxSkill
triggers:
  extensions:
    - ".xlsx"
    - ".csv"
  intents:
    - "spreadsheet"
    - "excel"
    - "csv"
requires:
  - openpyxl
author: axoviq.com
license: AGPL-3.0-or-later
---

# XLSX Skill

Reads `.xlsx` files using `openpyxl` and `.csv` files using the stdlib `csv`
module, returning all rows as comma-separated text.

## How to run this skill

Use the skill's own code. **Run this command first, on its own**, replacing `SOURCE`
with the .xlsx or .csv file path:

```bash
python -X utf8 -c "import asyncio,sys; from synthadoc.skills.xlsx.scripts.main import XlsxSkill; print(asyncio.run(XlsxSkill().extract(sys.argv[1])).text)" "SOURCE"
```

**Only if it fails with `ModuleNotFoundError`**, install what is missing and run it again.
The skill needs the Synthadoc package for its shared code, without Synthadoc's server or
dependencies:

```
python -m pip install --no-deps synthadoc
python -m pip install openpyxl
```

If it still fails, tell the user why and do not extract it another way unless they ask:
an answer produced by other code looks the same but is not this skill's.

## Setup

```bash
pip install openpyxl
```

`.csv` files use only the Python standard library — no additional install required.

## Standalone usage

```python
import asyncio
from synthadoc.skills.xlsx.scripts.main import XlsxSkill

skill = XlsxSkill()

async def main():
    result = await skill.extract("/path/to/data.xlsx")
    print(result.text)      # all rows as comma-separated text
    print(result.metadata)  # {"rows": N, "sheets": N}  (xlsx only)

asyncio.run(main())
```

## When this skill is used

- Source path ends with `.xlsx` or `.csv`
- User intent contains: `spreadsheet`, `excel`, `csv`
