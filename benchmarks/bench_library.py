"""Time everything a person does with a large library, one step after the other.

Run from the repository root:

    python -m benchmarks.bench_library --files 100000

The library is made up (``benchmarks/made_library.py``): no media files, so nothing is decoded
and the numbers are those of the searches, the rules, the lists and the plans. It is made once
in ``--dir`` and kept there; the steps work on a copy. Each step runs in a process of its own,
so its peak memory is its own. The window has a benchmark too (``benchmarks/bench_window.py``),
which runs as the last steps when PySide6 is installed.

One JSON document is printed on stdout (and written to ``--output``), a table on stderr. Every
step has a ``digest`` of what it found: two versions of the program that give the same digests
on the same library gave the same groups, decisions, reasons, plans and reports.

**Limits.** With 100,000 files the run fails (exit code 1) when a step misses its limit in
``LIMITS``. The lists have the goal of the plan, one second, which they keep to with room to
spare. The others have about five times what they took on the PC they were written on, because
the machines of the weekly job are two to three times slower and their load changes. Memory
hardly depends on the machine, so its limit is the goal itself, 500 MB (see ``MEMORY_LIMITS``
for the one step that misses it).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from benchmarks import made_library
from benchmarks.made_library import LIBRARY_FOLDER
from benchmarks.memory import MemoryProbe

SCHEMA = "mediasift-bench-library/1"
CHECKED_FILES = 100_000
MEMORY_LIMIT = 500_000_000
MEMORY_LIMITS = {"window_lists": 650_000_000}
"""Steps that miss the goal so far. This one holds 50,000 groups that were scrolled through and,
at the same time, a plan for 88,000 files (555 MB on Windows); the window with either stays under
it."""
PATIENCE = 900.0
"""Seconds after which a step is given up (``--patience``)."""
ROOT = Path(__file__).resolve().parents[1]

DECODING = frozenset(
    {
        "partial hashes",
        "full hashes",
        "image features",
        "video signatures",
        "audio fingerprints",
        "image quality",
        "video detail",
        "sound quality",
        "reading dates",
    }
)
"""Stages that read files. The library lacks nothing, so they must find nothing to do."""


# --------------------------------------------------------------------------- one step


@dataclass(slots=True)
class Clock:
    """What a step reports: its own time without preparing it, facts, and what it found."""

    seconds: float = 0.0
    facts: dict[str, Any] = field(default_factory=dict)
    found: list[Any] = field(default_factory=list)
    stages: dict[str, list[float]] = field(default_factory=dict)
    to_read: int = 0

    @contextlib.contextmanager
    def timed(self) -> Any:
        started = time.perf_counter()
        yield
        self.seconds += time.perf_counter() - started

    def job(self) -> Any:
        """A job that notes how long each stage ran, and any file it wanted to read."""
        from mediasift.api import JobContext, Progress

        def heard(progress: Progress) -> None:
            now = time.perf_counter()
            self.stages.setdefault(progress.stage, [now, now])[1] = now
            if progress.stage in DECODING:
                self.to_read = max(self.to_read, progress.total or 0)

        return JobContext(on_progress=heard)


Step = Callable[[Any, Clock], None]
"""Does its work on an open library, inside ``clock.timed()``."""


def _digest(parts: Iterable[Any]) -> str:
    """A hash of texts, numbers, dataclasses and generators of them, by their ``repr``."""
    total = hashlib.blake2b(digest_size=12)
    for part in parts:
        if isinstance(part, bytes):
            total.update(part)
        elif isinstance(part, str | int | tuple) or hasattr(part, "__dataclass_fields__"):
            total.update(repr(part).encode("utf-8", "surrogatepass"))
        else:
            total.update(_digest(part).encode())
        total.update(b"\0")
    return total.hexdigest()


def _find(kinds: tuple[str, ...], search: Callable[[Any, Any], Any]) -> Step:
    def step(library: Any, clock: Clock) -> None:
        job = clock.job()
        with clock.timed():
            summary = search(library, job)
        clock.facts["groups"] = {kind: library.count_groups(kind).groups for kind in kinds}
        if hasattr(summary, "issues"):  # in the order in which the threads met them
            summary = replace(summary, issues=())
        clock.found += [summary, *(library.iter_groups(kind) for kind in kinds)]

    return step


def _suggest(kind: str) -> Step:
    def step(library: Any, clock: Clock) -> None:
        job = clock.job()
        with clock.timed():
            info = library.suggest(kind, job)
        clock.facts.update(keep=info.keep, remove=info.remove, undecided=info.undecided)
        clock.found += [info, library.iter_groups(kind)]

    return step


def _preview(kind: str) -> Step:
    """What other rules would change: the folders are swapped, so that decisions do change."""

    def step(library: Any, clock: Clock) -> None:
        from mediasift.keeper import RuleChanges

        job = clock.job()
        changes = RuleChanges(folders={"Phone": "prefer", "Pictures": "avoid"})
        with clock.timed():
            found = library.preview_keeper_rules(kind, changes, job)
        clock.facts.update(changed=found.changed, other=found.other_changes)
        clock.found.append(found)

    return step


def _explain(kind: str) -> Step:
    def step(library: Any, clock: Clock) -> None:
        largest = max(library.iter_groups(kind), key=lambda group: len(group.members), default=None)
        if largest is None:
            return
        with clock.timed():
            found = library.explain_group(largest.id)
        clock.facts["members"] = len(found)
        clock.found.append(found)

    return step


def _details(kind: str) -> Step:
    """What the window reads about the files of the largest group when it is selected."""

    def step(library: Any, clock: Clock) -> None:
        largest = max(library.iter_groups(kind), key=lambda group: len(group.members), default=None)
        if largest is None:
            return
        with clock.timed():
            found = [library.file_details(member.file_id) for member in largest.members]
        clock.facts["members"] = len(found)
        clock.found += found

    return step


def _first_page(library: Any, clock: Clock) -> None:
    with clock.timed():
        page = library.list_groups("exact", limit=200)
    clock.found.append(page)


def _middle_page(library: Any, clock: Clock) -> None:
    """A page half way down the list. Its place is found first, as scrolling would have."""
    from mediasift.api import PageCursor

    half = library.count_groups("exact").groups // 2
    place = next(group for n, group in enumerate(library.iter_groups("exact")) if n == half)
    with clock.timed():
        page = library.list_groups(
            "exact", limit=200, after=PageCursor(place.reclaimable_bytes, place.id)
        )
    clock.found.append(page)


def _counts(library: Any, clock: Clock) -> None:
    from mediasift.api import KINDS

    with clock.timed():
        stats = library.stats()
        counts = [library.count_groups(kind) for kind in KINDS]
    clock.facts["groups_of_all_kinds"] = sum(count.groups for count in counts)
    clock.found += [(stats.files, stats.groups, stats.reclaimable_bytes, stats.issue_count)]
    clock.found += [(count.kind, count.groups, count.reclaimable_bytes) for count in counts]


def _history(library: Any, clock: Clock) -> None:
    with clock.timed():
        sessions = library.history(200)
    clock.facts["sessions"] = len(sessions)
    clock.found += [(s.id, s.kind, s.state, tuple(sorted(s.summary))) for s in sessions]


def _tally(kind: str) -> Step:
    """The line over the list of a review page: how much is decided."""

    def step(library: Any, clock: Clock) -> None:
        from mediasift.gui.review import read_tally

        job = clock.job()
        with clock.timed():
            tally = read_tally(kind)(library, job)
        clock.found.append((tally.groups, tally.files, tally.size))

    return step


def _report(form: str) -> Step:
    def step(library: Any, clock: Clock) -> None:
        with tempfile.TemporaryDirectory(dir=library.directory) as folder:
            path = Path(folder) / f"report.{form}"
            with clock.timed():
                summary = library.export_report(kind="exact", **{form: path})
            clock.facts["bytes"] = path.stat().st_size
            clock.found += [(summary.groups, summary.files), path.read_bytes()]

    return step


def _plan(kind: str) -> Step:
    """What applying the decisions would do: the dry run, which reads and moves nothing."""

    def step(library: Any, clock: Clock) -> None:
        job = clock.job()
        with clock.timed():
            plan = library.plan(kind, job=job)
        clock.facts.update(files=len(plan.files), warnings=len(plan.warnings))
        clock.found.append(plan)

    return step


def _target(library: Any, name: str) -> Path:
    """A folder to organize into, which is not there yet."""
    root = next(root.path for root in library.list_roots() if root.path.name == name)
    return Path(root) / "Organized"


def _organize(library: Any, clock: Clock) -> None:
    job = clock.job()
    with clock.timed():
        plan = library.organize_plan(
            _target(library, "Pictures"), media_types=("image", "video"), job=job
        )
    clock.facts.update(moves=len(plan.moves), refused=len(plan.refused))
    clock.found.append(plan)


def _music(library: Any, clock: Clock) -> None:
    job = clock.job()
    with clock.timed():
        plan = library.music_plan(_target(library, "Music"), job=job)
    clock.facts.update(moves=len(plan.moves), refused=len(plan.refused))
    clock.found.append(plan)


def _tags(library: Any, clock: Clock) -> None:
    job = clock.job()
    with clock.timed():
        report = library.tag_report(job=job)
        fixes = library.tag_fix_plan(job=job)
    clock.facts.update(spellings=len(report.spellings), fixes=len(fixes.fixes))
    clock.found += [report, fixes]


def _open(library: Any, clock: Clock) -> None:
    """Opening is what every step does first; this one only says how long it took."""
    clock.seconds = clock.facts["open_seconds"]


STEPS: Mapping[str, Step] = {
    "open": _open,
    "find_exact": _find(("exact",), lambda library, job: library.find_exact(job)),
    "find_exact_again": _find(("exact",), lambda library, job: library.find_exact(job)),
    "find_similar": _find(("similar_image",), lambda library, job: library.find_similar(None, job)),
    "find_bursts": _find(("burst",), lambda library, job: library.find_bursts(job)),
    "find_videos": _find(("similar_video",), lambda library, job: library.find_videos(None, job)),
    "find_clips": _find(("video_clip",), lambda library, job: library.find_clips(job)),
    "find_audio": _find(
        ("similar_audio", "voice_note", "audio_tags"),
        lambda library, job: library.find_audio(job),
    ),
    "suggest_exact": _suggest("exact"),
    "suggest_similar": _suggest("similar_image"),
    "suggest_bursts": _suggest("burst"),
    "suggest_videos": _suggest("similar_video"),
    "suggest_clips": _suggest("video_clip"),
    "suggest_audio": _suggest("similar_audio"),
    "suggest_voice": _suggest("voice_note"),
    "suggest_tags": _suggest("audio_tags"),
    "suggest_similar_again": _suggest("similar_image"),
    "preview_exact": _preview("exact"),
    "preview_similar": _preview("similar_image"),
    "explain_copies": _explain("exact"),
    "explain_similar": _explain("similar_image"),
    "explain_burst": _explain("burst"),
    "details_copies": _details("exact"),
    "details_burst": _details("burst"),
    "report_csv": _report("csv"),
    "report_html": _report("html"),
    "plan_exact": _plan("exact"),
    "plan_similar": _plan("similar_image"),
    "plan_pictures": _organize,
    "plan_music": _music,
    "tag_report": _tags,
    "tally_similar": _tally("similar_image"),
}
"""On the library with every feature, in this order: later steps need what earlier ones store."""

LIST_STEPS: Mapping[str, Step] = {
    "list_open": _open,
    "list_first_page": _first_page,
    "list_middle_page": _middle_page,
    "list_counts": _counts,
    "list_history": _history,
    "list_tally": _tally("exact"),
    "list_report_csv": _report("csv"),
}
"""On the library with as many groups as files and 10,000 logged operations."""

WINDOW_STEPS = {"window": "main", "window_lists": "lists"}

NEEDS_WINDOW = frozenset({"tally_similar", "list_tally"})


def run_step(name: str, folder: Path) -> dict[str, Any]:
    """Run one step on the library in ``folder`` in this process and say what it took."""
    from mediasift.api import Library

    step = {**STEPS, **LIST_STEPS}[name]
    probe = MemoryProbe()
    before = probe.peak()
    clock = Clock()
    started = time.perf_counter()
    with Library.open(folder / LIBRARY_FOLDER) as library:
        clock.facts["open_seconds"] = round(time.perf_counter() - started, 4)
        step(library, clock)
        peak = probe.peak()  # before the digest, which reads the result again
        digest = _digest(clock.found)
    if name not in ("open", "list_open"):
        del clock.facts["open_seconds"]
    result: dict[str, Any] = {
        "seconds": round(clock.seconds, 4),
        "peak_bytes": peak,
        "baseline_bytes": before,
        **clock.facts,
        "digest": digest,
    }
    if clock.stages:
        result["stages"] = {n: round(b - a, 2) for n, (a, b) in clock.stages.items()}
    if clock.to_read:
        result["files_to_read"] = clock.to_read
    return result


# --------------------------------------------------------------------------- limits

LIMITS: Mapping[str, float] = {
    "open": 1,
    "find_exact": 25,
    "find_exact_again": 25,
    "find_similar": 100,
    "find_bursts": 50,
    "find_videos": 150,
    "find_clips": 280,
    "find_audio": 160,
    "suggest_exact": 12,
    "suggest_similar": 90,
    "suggest_bursts": 20,
    "suggest_videos": 10,
    "suggest_clips": 5,
    "suggest_audio": 20,
    "suggest_voice": 5,
    "suggest_tags": 5,
    "suggest_similar_again": 90,
    "preview_exact": 10,
    "preview_similar": 90,
    "explain_copies": 4,
    "explain_similar": 4,
    "explain_burst": 4,
    "details_copies": 7,
    "details_burst": 14,
    "report_csv": 7,
    "report_html": 7,
    "plan_exact": 60,
    "plan_similar": 60,
    "plan_pictures": 120,
    "plan_music": 16,
    "tag_report": 16,
    "tally_similar": 1,
    "list_open": 1,
    "list_first_page": 1,
    "list_middle_page": 1,
    "list_counts": 1,
    "list_history": 1,
    "list_tally": 5,
    "list_report_csv": 160,
}
"""Seconds with 100,000 files; see the module docstring."""
PAGE_SECONDS, PAGE_STALL = 2.5, 500
"""The same for a page of the window: seconds until its first rows are drawn, and milliseconds
without an answer. The goals are 1 s and 100 ms on a PC such as the one this was written on."""
JOBS = ("organize", "tags")
"""Pages that wait for a job which has a step and a limit of its own."""


def misses(name: str, result: Mapping[str, Any]) -> list[str]:
    """What a step at 100,000 files did not keep to, in words."""
    found = []
    limit = LIMITS.get(name)
    if limit is not None and result["seconds"] > limit:
        found.append(f"{name} took {result['seconds']:.2f} s, the limit is {limit:g} s")
    memory = MEMORY_LIMITS.get(name, MEMORY_LIMIT)
    if result["peak_bytes"] > memory:
        needed, allowed = result["peak_bytes"] / 1e6, memory / 1e6
        found.append(f"{name} needed {needed:.0f} MB, the limit is {allowed:.0f} MB")
    for page, numbers in result.get("pages", {}).items():
        if page.startswith(JOBS):
            continue
        if numbers.get("rows", 0) > PAGE_SECONDS:
            found.append(f"{name}, {page}: {numbers['rows']:.2f} s until its rows were drawn")
        if numbers["stall"] > PAGE_STALL:
            found.append(f"{name}, {page}: no answer for {numbers['stall']} ms")
    return found


# --------------------------------------------------------------------------- the whole run


def _made(folder: Path, files: int, lists: bool) -> tuple[Path, made_library.Facts, float]:
    """The kept library for these numbers, made now when there is none."""
    place = folder / f"{'lists' if lists else 'main'}-{files}"
    facts = made_library.kept(place, files)
    if facts is not None:
        return place, facts, 0.0
    if place.exists():
        # Never delete what may not be ours: an unfinished or older library is moved aside.
        place.rename(place.with_name(f"{place.name}-old-{time.time_ns()}"))
    started = time.perf_counter()
    make = made_library.make_lists if lists else made_library.make_library
    facts = make(place, files)
    return place, facts, round(time.perf_counter() - started, 1)


def _copied(place: Path, work: Path) -> Path:
    """The library to work on: the steps store groups and decisions in it. Its roots are still
    the empty folders of the kept one, which no step writes to."""
    copy = work / place.name
    (copy / LIBRARY_FOLDER).mkdir(parents=True)
    database = f"{LIBRARY_FOLDER}/library.db"
    shutil.copyfile(place / database, copy / database)
    return copy


def give_up_after(seconds: float, probe: MemoryProbe) -> None:
    """End this process when a step takes longer, with an answer that says so.

    From inside, as ending it from outside would only end the starter of a virtual
    environment on Windows and leave the real one running.
    """

    def end() -> None:
        answer = {"seconds": seconds, "peak_bytes": probe.peak(), "gave_up": True}
        print(json.dumps(answer), flush=True)
        os._exit(0)

    timer = threading.Timer(seconds, end)
    timer.daemon = True
    timer.start()


def _in_process(module: str, arguments: list[str]) -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-m", module, *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        env={**os.environ, "PYTHONUTF8": "1"},
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"{' '.join(arguments)} failed:\n{done.stderr[-4000:]}")
    found: dict[str, Any] = json.loads(done.stdout.splitlines()[-1])
    return found


def _repeated(name: str, where: list[str], repeat: int) -> dict[str, Any]:
    """The step a few times: the median time, the highest peak."""
    runs = [
        _in_process("benchmarks.bench_library", ["--run-step", name, *where]) for _ in range(repeat)
    ]
    middle = statistics.median_low(run["seconds"] for run in runs)
    result = next(run for run in runs if run["seconds"] == middle)
    result["peak_bytes"] = max(run["peak_bytes"] for run in runs)
    return result


def _has_window() -> bool:
    from importlib.util import find_spec

    return find_spec("PySide6") is not None


def run_benchmark(
    files: int,
    folder: Path,
    *,
    steps: Iterable[str] | None = None,
    repeat: int = 1,
    patience: float = PATIENCE,
    tell: Callable[[str], None] = lambda line: None,
) -> dict[str, Any]:
    """Make the libraries where they are lacking, and run the steps on a copy of them."""
    wanted = [*STEPS, *LIST_STEPS, *WINDOW_STEPS] if steps is None else list(steps)
    unknown = [name for name in wanted if name not in {**STEPS, **LIST_STEPS, **WINDOW_STEPS}]
    if unknown:
        raise ValueError(f"there is no step {unknown[0]!r}")
    skipped = [] if _has_window() else [*WINDOW_STEPS, *NEEDS_WINDOW]
    wanted = [name for name in wanted if name not in skipped]
    results: dict[str, dict[str, Any]] = {}
    build: dict[str, float] = {}
    planted: dict[str, int] = {}
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"work-{files}-", dir=folder) as work_name:
        places: dict[bool, Path] = {}
        for lists in (False, True):
            names = [
                n for n in wanted if (n in LIST_STEPS or WINDOW_STEPS.get(n) == "lists") is lists
            ]
            if not names:
                continue
            place, facts, seconds = _made(folder, files, lists)
            build["lists" if lists else "main"] = seconds
            if not lists:
                planted = made_library.plain(facts)
            places[lists] = _copied(place, Path(work_name))
            where = ["--library", str(places[lists]), "--patience", str(patience)]
            for name in names:
                if name in WINDOW_STEPS:
                    result = _in_process("benchmarks.bench_window", where)
                else:
                    result = _repeated(name, where, repeat)
                results[name] = result
                tell(line_of(name, result))
        for name, result in results.items():
            if result.get("gave_up"):
                failures.append(f"{name} was given up after {result['seconds']:g} s")
                continue
            if result.get("files_to_read"):
                failures.append(f"{name} wanted to read {result['files_to_read']} files")
            if files == CHECKED_FILES:
                failures += misses(name, result)
    failures += not_found(planted, results)
    return {
        "schema": SCHEMA,
        "files": files,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "build_seconds": build,
        "planted": planted,
        "steps": results,
        "skipped": skipped,
        "failures": failures,
        "ok": not failures,
    }


def not_found(planted: Mapping[str, int], results: Mapping[str, Any]) -> list[str]:
    """A fast search that finds nothing fails: at least nine in ten planted groups are there."""
    wanted = {
        "find_exact": ("exact", "exact_groups"),
        "find_similar": ("similar_image", "similar_images"),
        "find_bursts": ("burst", "bursts"),
        "find_videos": ("similar_video", "similar_videos"),
        "find_audio": ("similar_audio", "similar_sounds"),
    }
    found = []
    for step, (kind, name) in wanted.items():
        if "groups" not in results.get(step, {}):
            continue
        groups, least = results[step]["groups"][kind], int(0.9 * planted[name])
        if groups < least:
            found.append(f"{step} found {groups} groups of {planted[name]} planted")
    return found


# --------------------------------------------------------------------------- output


def line_of(name: str, result: Mapping[str, Any]) -> str:
    """A step as a line of the table; the window has a line for each page below it."""
    peak = result["peak_bytes"] / 1e6
    shown = {**result.get("groups", {}), **result}
    notes = ", ".join(
        f"{key} {value}"
        for key, value in shown.items()
        if key not in _COLUMNS and not isinstance(value, dict)
    )
    lines = [f"{name:24}{result['seconds']:>10.2f} s{peak:>8.0f} MB  {notes}"]
    for page, numbers in result.get("pages", {}).items():
        facts = " ".join(f"{key} {value}" for key, value in numbers.items())
        lines.append(f"    {page:24} {facts}")
    return "\n".join(lines)


_COLUMNS = frozenset({"seconds", "peak_bytes", "baseline_bytes", "digest"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark a large made-up library.")
    parser.add_argument("--files", type=int, default=10_000, help="files in the library")
    parser.add_argument("--output", type=Path, help="also write the JSON here")
    parser.add_argument("--dir", type=Path, help="folder where the made libraries are kept")
    parser.add_argument("--steps", help="only these steps, separated by commas")
    parser.add_argument("--repeat", type=int, default=1, help="runs of each step (the median)")
    parser.add_argument(
        "--patience", type=float, default=PATIENCE, help="seconds before a step is given up"
    )
    parser.add_argument("--run-step", help=argparse.SUPPRESS)
    parser.add_argument("--library", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.run_step:
        give_up_after(args.patience, MemoryProbe())
        print(json.dumps(run_step(args.run_step, args.library)))
        return 0
    if args.files < 1000:
        parser.error("--files must be at least 1000")

    def tell(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    with _folder(args.dir) as kept:
        result = run_benchmark(
            args.files,
            kept,
            steps=args.steps.split(",") if args.steps else None,
            repeat=args.repeat,
            patience=args.patience,
            tell=tell,
        )
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    for failure in result["failures"]:
        tell(f"MISSED: {failure}")
    return 0 if result["ok"] else 1


@contextlib.contextmanager
def _folder(chosen: Path | None) -> Any:
    """``chosen``, or a folder that is gone afterwards."""
    if chosen is not None:
        chosen.mkdir(parents=True, exist_ok=True)
        yield chosen.resolve()
        return
    with tempfile.TemporaryDirectory(prefix="mediasift-bench-") as name:
        yield Path(name)


if __name__ == "__main__":
    sys.exit(main())
