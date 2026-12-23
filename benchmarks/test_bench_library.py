"""The benchmark of a large library with its own processes and the window, run on demand:
``pytest benchmarks -m bench``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks.bench_library import SCHEMA, main

pytestmark = pytest.mark.bench


def test_command_line_runs_steps_and_the_window(tmp_path: Path) -> None:
    pytest.importorskip("PySide6")
    out = tmp_path / "bench.json"
    steps = "find_exact,find_similar,suggest_exact,list_first_page,window"
    arguments = ["--files", "1000", "--dir", str(tmp_path / "kept"), "--steps", steps]
    assert main([*arguments, "--output", str(out)]) == 0
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["schema"] == SCHEMA and result["ok"]
    assert set(result["steps"]) == set(steps.split(","))
    assert result["steps"]["window"]["pages"]["exact"]["groups"] > 0
    assert main([*arguments]) == 0  # on the kept library
