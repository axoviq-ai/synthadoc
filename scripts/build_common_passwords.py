# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Build ``synthadoc/auth/data/common_passwords.txt`` from public lists you have downloaded.

    python scripts/build_common_passwords.py --all FILE [--all FILE ...] [--long FILE ...]

``--all`` files contribute every entry; ``--long`` files only entries of 12 or more
characters (the length rule already refuses shorter ones). Entries are lowercased, entries
shorter than 4 characters dropped (the policy never matches those), then deduplicated and
sorted, one per line.

Provenance. The list shipped in the package comes from one file only: SecLists,
``Passwords/Common-Credentials/10k-most-common.txt`` (MIT licence, fetched 2026-12-03). Its
notice and the file's SHA-256 are in ``synthadoc/auth/data/common_passwords.NOTICE.txt``, which
must stay beside the list. Check the licence of any further list before adding it with
``--long`` or ``--all``: the SecLists repository does not state one for each file.
"""
from __future__ import annotations

import argparse
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "synthadoc" / "auth" / "data" / "common_passwords.txt"
LONG = 12
MINIMUM = 4


def build(all_lengths: list[Path], long_only: list[Path]) -> list[str]:
    words: set[str] = set()
    for path, floor in [(p, MINIMUM) for p in all_lengths] + [(p, LONG) for p in long_only]:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            word = line.strip().lower()
            if len(word) >= floor and word.isprintable():
                words.add(word)
    return sorted(words)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="append", default=[], type=Path, dest="all_lengths")
    parser.add_argument("--long", action="append", default=[], type=Path, dest="long_only")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    if not (args.all_lengths or args.long_only):
        parser.error("give at least one --all or --long file")
    words = build(args.all_lengths, args.long_only)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(words) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(words)} entries ({args.output.stat().st_size} bytes) to {args.output}")


if __name__ == "__main__":
    main()
