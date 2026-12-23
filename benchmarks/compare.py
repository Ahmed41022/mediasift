"""Two results of ``bench_library`` beside each other: times, memory, and whether every step
found the same.

    python -m benchmarks.compare before.json after.json

Ends with exit code 1 when a step of both has another digest. Run both on the same kept
libraries (``--dir``) with the same ``--steps``: what is found includes the numbers of groups.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def rows_of(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[tuple[str, ...]]:
    """One row for each step that is in both, pages of the window included."""
    rows = []
    for name, now in after["steps"].items():
        then = before["steps"].get(name)
        if then is None:
            continue
        rows.append((name, _time(then), _time(now), _memory(then), _memory(now), _same(then, now)))
        for page, numbers in now.get("pages", {}).items():
            earlier = then.get("pages", {}).get(page)
            if earlier is not None:
                rows.append((f"  {page}", _page(earlier), _page(numbers), "", "", ""))
    return rows


def _time(step: Mapping[str, Any]) -> str:
    return f"{'over ' if step.get('gave_up') else ''}{step['seconds']:.2f} s"


def _memory(step: Mapping[str, Any]) -> str:
    return f"{step['peak_bytes'] / 1e6:.0f} MB"


def _page(numbers: Mapping[str, Any]) -> str:
    seconds = numbers.get("rows", numbers.get("seconds"))
    return f"{seconds:.2f} s, stall {numbers['stall']} ms"


def _same(before: Mapping[str, Any], after: Mapping[str, Any]) -> str:
    digests = before.get("digest"), after.get("digest")
    if None in digests:
        return ""
    return "same" if digests[0] == digests[1] else "DIFFERS"


def main(argv: Sequence[str] | None = None) -> int:
    paths = list(sys.argv[1:] if argv is None else argv)
    if len(paths) != 2:
        print(__doc__)
        return 2
    before, after = (json.loads(Path(path).read_text(encoding="utf-8")) for path in paths)
    rows = rows_of(before, after)
    table = [("step", "before", "after", "memory", "memory", "found"), *rows]
    widths = [max(len(row[column]) for row in table) for column in range(6)]
    for row in table:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)))
    return 1 if any(row[-1] == "DIFFERS" for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
