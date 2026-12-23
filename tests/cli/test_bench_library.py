"""The benchmark of a large library must not rot: a small one is made and searched here."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from benchmarks import bench_library, made_library

FILES = 1000


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, made_library.Facts]:
    folder = tmp_path_factory.mktemp("made")
    return folder, made_library.make_library(folder, FILES)


def test_the_library_is_known_again_only_for_its_own_numbers(
    made: tuple[Path, made_library.Facts],
) -> None:
    folder, facts = made
    assert facts.images + facts.videos + facts.sounds == FILES
    assert made_library.kept(folder, FILES) == facts
    assert made_library.kept(folder, FILES + 1) is None


def test_the_same_seed_gives_the_same_files() -> None:
    first, _ = made_library.make_files(FILES, 3)
    second, _ = made_library.make_files(FILES, 3)
    assert [(m.rel_path, m.size, m.metadata) for m in first] == [
        (m.rel_path, m.size, m.metadata) for m in second
    ]
    assert list(first[7].features()) == list(second[7].features())


def test_the_steps_find_what_was_planted_and_read_no_file(
    made: tuple[Path, made_library.Facts],
) -> None:
    folder, facts = made
    steps = ("find_exact", "find_similar", "find_bursts", "find_videos", "find_audio")
    results = {name: bench_library.run_step(name, folder) for name in steps}
    results["suggest_exact"] = bench_library.run_step("suggest_exact", folder)
    results["plan_pictures"] = bench_library.run_step("plan_pictures", folder)
    assert not [name for name, result in results.items() if result.get("files_to_read")]
    assert not bench_library.not_found(made_library.plain(facts), results)
    assert results["suggest_exact"]["remove"] >= facts.exact_groups
    again = bench_library.run_step("find_exact", folder)
    assert again["groups"] == results["find_exact"]["groups"]
    assert json.loads(json.dumps(results)) == results


def test_the_lists_have_as_many_groups_as_files(tmp_path: Path) -> None:
    made_library.make_lists(tmp_path, FILES, operations=100)
    counts = bench_library.run_step("list_counts", tmp_path)
    assert counts["groups_of_all_kinds"] == FILES
    assert bench_library.run_step("list_history", tmp_path)["sessions"] == 2


def test_a_step_over_its_limit_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench_library, "LIMITS", {"find_exact": 2.0})
    kept = {"seconds": 1.9, "peak_bytes": 499_000_000}
    assert bench_library.misses("find_exact", kept) == []
    slow = {"seconds": 2.1, "peak_bytes": 501_000_000}
    assert len(bench_library.misses("find_exact", slow)) == 2
    pages = {
        "exact": {"rows": 2.4, "settled": 9.0, "stall": 40},
        "burst": {"rows": 2.6, "stall": 501},
        "burst: scroll": {"seconds": 60.0, "stall": 20},
        "organize: music": {"rows": 60.0, "stall": 900},
    }
    told = bench_library.misses("window", {**kept, "pages": pages})
    assert len(told) == 2 and all("burst" in line for line in told)


def test_every_step_has_a_limit() -> None:
    assert set(bench_library.LIMITS) == {*bench_library.STEPS, *bench_library.LIST_STEPS}


def test_peak_memory_is_that_of_the_step_itself() -> None:
    """On Linux ``ru_maxrss`` begins with the peak of the process that started this one."""
    child = "from benchmarks.memory import MemoryProbe; print(MemoryProbe().peak())"
    parent = (
        "import subprocess, sys\n"
        "held = b'x' * (300 << 20)\n"
        f"subprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
        "print(len(held))"
    )
    done = subprocess.run(
        [sys.executable, "-c", parent], capture_output=True, text=True, check=True
    )
    peak = int(done.stdout.split()[0])
    assert 1 << 20 < peak < 100 << 20
