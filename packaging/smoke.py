"""Try a packaged or installed MediaSift the way a user would, and say whether it works.

    python packaging/smoke.py --cli PROGRAM [--window PROGRAM] [--expect heic,raw,window,ffmpeg]

The same test serves the bare bundle, an installed program, the AppImage and the wheel in a new
virtual environment. It is run by the Python of the checkout with its ``dev`` extra, which makes
the pictures, sounds and videos; the program under test gets none of that: a clean environment,
a working folder elsewhere, a library of its own, and media in a folder whose name has spaces
and Arabic letters. Every step is one line, and the exit code is 0 only when all are right.

``--expect`` names the parts that must work here. A part that is not named is not looked at, so
name everything the package promises.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

PARTS = ("heic", "raw", "window", "ffmpeg")
FOLDER = "smoke test صور العائلة"
ARABIC = "شاطئ"
LANGUAGES = {"ar", "en"}
FEWEST_PAGES = 10
TIME_LIMIT = 240.0
"""Seconds any one start of the program may take; the slowest takes a few."""
QUARANTINE = ".mediasift-quarantine"

Files = dict[str, tuple[bytes, int]]
"""Path below the folder: what is in the file, and its time of change."""


class Failed(Exception):
    """Something is not as it should be. The message says what."""


def expect(right: object, message: str) -> None:
    if not right:
        raise Failed(message)


# --------------------------------------------------------------------------- running programs


@dataclass(frozen=True)
class Answer:
    """What a program said and how it ended."""

    command: str
    code: int
    out: bytes
    err: bytes

    @property
    def text(self) -> str:
        return self.out.decode("utf-8", errors="replace")

    @property
    def errors(self) -> str:
        return self.err.decode("utf-8", errors="replace")

    def ended_with(self, code: int) -> Answer:
        """This answer, when the exit code is ``code`` and there is no traceback."""
        expect(b"Traceback" not in self.err + self.out, f"a traceback: {self._story()}")
        expect(self.code == code, f"exit code {self.code}, not {code}: {self._story()}")
        return self

    def document(self, code: int = 0) -> dict[str, Any]:
        """The one JSON document on the output."""
        self.ended_with(code)
        try:
            document: dict[str, Any] = json.loads(self.out.decode("utf-8"))
        except ValueError as exc:
            raise Failed(f"no JSON in UTF-8 ({exc}): {self._story()}") from exc
        return document

    def _story(self) -> str:
        said = (self.errors.strip() or self.text.strip())[-1500:]
        return f"{self.command}\n    " + "\n    ".join(said.splitlines())


def clean_environment(home: Path) -> dict[str, str]:
    """This environment without anything that could help a package that misses something."""
    unwanted = ("PYTHON", "MEDIASIFT", "QT_PLUGIN", "QML", "LD_LIBRARY_PATH", "VIRTUAL_ENV")
    environment = {n: v for n, v in os.environ.items() if not n.startswith(unwanted)}
    environment["MEDIASIFT_HOME"] = str(home / "library")
    if sys.platform != "win32":
        # Never the user's own data folder, whatever the program does.
        environment.update(HOME=str(home), XDG_DATA_HOME=str(home / "data"))
        for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
            environment.pop(name, None)
    return environment


def run(
    command: Sequence[str],
    environment: Mapping[str, str],
    folder: Path,
    *,
    limit: float = TIME_LIMIT,
    detached: bool = False,
) -> Answer:
    """Run a program to its end. After ``limit`` seconds it is ended, with all it started.

    ``detached`` starts it on Windows as the desktop does: without a console or any stream.
    """
    options: dict[str, Any] = {} if detached else {"stdout": subprocess.PIPE}
    if not detached:
        options.update(stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    if sys.platform == "win32":
        flag = subprocess.DETACHED_PROCESS if detached else subprocess.CREATE_NO_WINDOW
        options["creationflags"] = flag
    else:
        options["start_new_session"] = True
    line = " ".join([Path(command[0]).name, *command[1:]])
    try:
        process = subprocess.Popen(command, env=dict(environment), cwd=folder, **options)
    except OSError as exc:
        raise Failed(f"it cannot be started: {exc}") from exc
    try:
        out, err = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        _end(process)
        raise Failed(f"not over after {limit:g} seconds: {line}") from None
    return Answer(line, process.returncode, out or b"", err or b"")


def _end(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.communicate()


# --------------------------------------------------------------------------- the media


def files_in(folder: Path) -> Files:
    """Every file below ``folder`` with its bytes and time."""
    return {
        file.relative_to(folder).as_posix(): (file.read_bytes(), file.stat().st_mtime_ns)
        for file in sorted(folder.rglob("*"))
        if file.is_file()
    }


@dataclass
class Planted:
    """The media that were made, and which of them belong together."""

    folder: Path
    count: dict[str, int]
    exact: set[frozenset[str]]
    similar: set[frozenset[str]]
    videos: set[frozenset[str]]
    sounds: set[frozenset[str]]


def plant(folder: Path, work: Path, parts: Sequence[str]) -> Planted:
    """Make a small library: copies, changed copies, and files that belong to nothing."""
    from tests.media import images

    planted = Planted(folder, {"image": 6}, set(), set(), set(), set())
    beach = images.scene(1)
    first = images.save_jpeg(beach, folder / "IMG_0001.jpg", quality=92)
    copy = folder / "2023" / ARABIC / f"{ARABIC} نسخة.jpg"
    copy.parent.mkdir(parents=True)
    shutil.copyfile(first, copy)
    small = images.save_webp(beach.resize((600, 450)), folder / "sent" / "beach small.webp")
    alike = [first, copy, small]
    other = images.save_png(images.scene(2, (640, 480)), folder / "other.png")
    twin = folder / "2023" / "other (2).png"
    shutil.copyfile(other, twin)
    images.save_jpeg(images.scene(3, (640, 480)), folder / "alone.jpg")
    planted.exact = {_group(folder, first, copy), _group(folder, other, twin)}
    if "heic" in parts:
        expect(images.heif_available(), "making HEIC needs pillow-heif: pip install -e '.[dev]'")
        alike.append(images.save_heic(beach, folder / "2023" / "IMG_0001.HEIC"))
        planted.count["image"] += 1
    planted.similar = {_group(folder, *alike)}  # copies alone are no group of alike pictures
    if "raw" in parts:
        _plant_raw(planted)
    if "ffmpeg" in parts:
        _plant_sound_and_video(planted, work)
    _give_times(folder)
    return planted


def _plant_raw(planted: Planted) -> None:
    from tests.media.dng import write_dng

    # Without a preview inside, so that LibRaw itself has to develop them.
    names = ("DSC_1.dng", "raw/DSC_1 again.dng")
    pair = [planted.folder / name for name in names]
    pair[1].parent.mkdir()
    for number, path in enumerate(pair):
        write_dng(path, seed=4, width=480, height=320, model=f"Camera {number}", preview=False)
    planted.similar.add(_group(planted.folder, *pair))
    planted.count["image"] += 2


def _plant_sound_and_video(planted: Planted, work: Path) -> None:
    from tests.media import audio, video

    folder = planted.folder
    film = video.scene_video(folder / "video" / "رحلة.mp4", seed=5, audio=True)
    copies = [film, video.scaled(film, folder / "video" / "sent.mp4", width=120)]
    video.scene_video(folder / "video" / "another.mp4", seed=6)
    planted.videos = {_group(folder, *copies)}
    planted.count["video"] = 3
    wav = audio.write_wav(work / "song.wav", audio.song(7, 20.0))
    song = [audio.encode(wav, folder / "music" / name) for name in ("أغنية.flac", "song.ogg")]
    other = audio.write_wav(work / "other.wav", audio.song(8, 20.0))
    audio.encode(other, folder / "music" / "other.flac")
    planted.sounds = {_group(folder, *song)}
    planted.count["audio"] = 3


def _give_times(folder: Path) -> None:
    """Old and different times, with a part of a second: they have to survive an undo."""
    files = sorted(file for file in folder.rglob("*") if file.is_file())
    for number, file in enumerate(files):
        when = 1_600_000_000_123_456_700 + number * 86_400_000_000_000
        os.utime(file, ns=(when, when))


def _group(folder: Path, *paths: Path) -> frozenset[str]:
    return frozenset(path.relative_to(folder).as_posix() for path in paths)


# --------------------------------------------------------------------------- the test


class Smoke:
    """The steps, in the order a user would take them."""

    def __init__(self, cli: str, window: str | None, parts: Sequence[str], work: Path) -> None:
        self.cli, self.window, self.parts = cli, window, parts
        self.home = work / "home"
        self.elsewhere = work / "somewhere else"
        self.made = work / "made"
        for folder in (self.home, self.elsewhere, self.made):
            folder.mkdir(parents=True)
        self.media = work / FOLDER
        self.library = self.home / "library"
        self.environment = clean_environment(self.home)
        self.installed = ""
        self.planted: Planted | None = None

    def steps(self) -> list[tuple[str, Callable[[], object], bool]]:
        """Name, step, and whether the steps after it make no sense without it."""
        steps: list[tuple[str, Callable[[], object], bool]] = [
            ("version", self.version, True),
            ("what doctor says", self.doctor, True),
            ("programs it starts get a clean environment", self.child_environment, False),
            ("errors are said, with an exit code", self.errors, False),
        ]
        if "window" in self.parts:
            steps.append(("doctor opens every page of the window", self.doctor_window, False))
        if self.window is not None:
            steps.append(("the window program opens every page", self.window_check, False))
            steps.append(("the window program refuses a wrong option", self.window_error, False))
        steps += [
            ("making media, and a scan", self.scan, True),
            ("the library has every migration", self.migrations, False),
            ("identical files", self.exact, True),
            ("Arabic names in a pipe", self.names, False),
            ("pictures that look alike", self.similar, True),
        ]
        if "ffmpeg" in self.parts:
            steps.append(("copies of videos", self.videos, False))
            steps.append(("copies of songs", self.sounds, False))
        steps += [
            ("suggestions", self.suggestions, True),
            ("a dry run changes nothing", self.dry_run, True),
            ("apply moves what was planned, nothing else", self.apply, True),
            ("undo brings back every byte and time", self.undo, True),
            ("reports", self.reports, False),
            ("a file changed since the scan is refused", self.changed_file, False),
            ("a read-only folder is refused", self.read_only, False),
            ("no errors in the log", self.log, False),
        ]
        return steps

    # --- the program itself ---

    def version(self) -> None:
        source = (ROOT / "src/mediasift/__init__.py").read_text(encoding="utf-8")
        wanted = re.search(r'__version__ = "(.+)"', source)
        assert wanted is not None
        said = self._run("--version").ended_with(0).text.strip()
        expect(said.split()[-1] == wanted[1], f"it says {said!r}, the checkout is {wanted[1]}")

    def doctor(self) -> None:
        answer = self._run("--json", "doctor")
        # 1 says that a part does not work, and which one stands in the document.
        document = answer.document(1 if answer.code == 1 else 0)
        self.installed = document["installed"]
        for name in (*self.parts, *(["ffprobe"] if "ffmpeg" in self.parts else [])):
            part = document["parts"][name]
            expect(part["state"] == "ready", f"{name} is {part['state']}: {part['detail']}")
        expect(Path(document["library"]["path"]) == self.library, "it names another library")
        expect(not self.library.exists(), "doctor made a library")
        answer.ended_with(0)
        self._run("doctor").ended_with(0)

    def child_environment(self) -> None:
        """A made-up ffmpeg writes down what it was started with."""
        told = self.made / "told.json"
        tool = _spying_tool(self.made, told)
        library = self.home / "spied"
        library.mkdir()
        (library / "config.toml").write_text(
            f"[tools]\nffmpeg = {json.dumps(str(tool))}\n", encoding="utf-8"
        )
        environment = {**self.environment, "LD_LIBRARY_PATH": "/smoke/libraries"}
        if sys.platform == "win32":
            del environment["LD_LIBRARY_PATH"]
        self._run("--library", str(library), "doctor", environment=environment)
        expect(told.is_file(), "the ffmpeg of the settings was not started")
        found = json.loads(told.read_text(encoding="utf-8"))
        given = found["environment"]
        expect(
            given.get("LD_LIBRARY_PATH") == environment.get("LD_LIBRARY_PATH"),
            f"LD_LIBRARY_PATH is {given.get('LD_LIBRARY_PATH')}",
        )
        # As a Python package MediaSift shares its environment with PySide6, which leaves a note.
        marks = ("_PYI_", "PYSIDE6_") if self.installed == "bundle" else ("_PYI_",)
        for name, value in given.items():
            ours = name.startswith(marks) or name in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH")
            expect(not ours and name != "LD_LIBRARY_PATH_ORIG", f"{name} is set: {value}")
        expect("_internal" not in given.get("PATH", ""), f"PATH is {given.get('PATH')}")
        expect(not found["dll_folder"], f"DLLs are looked for in {found['dll_folder']}")

    def errors(self) -> None:
        nowhere = str(self.elsewhere / "لا شيء")
        answer = self._run("scan", nowhere).ended_with(1)
        expect("error:" in answer.errors, f"no error is said: {answer.errors!r}")
        self._run("no-such-command").ended_with(2)
        document = self._run("--json", "scan", nowhere).document(code=1)
        expect(document["error"]["exit_code"] == 1, "the JSON of an error has no exit code")

    # --- the window ---

    def doctor_window(self) -> None:
        answer = self._run("--json", "doctor", "--window")
        # 1 says that something was found, and what it is stands in the document.
        self._expect_pages(answer.document(1 if answer.code == 1 else 0)["window"])
        answer.ended_with(0)

    def window_check(self) -> None:
        file = self.made / "فحص window.json"
        answer = self._run_window("--check", str(file))
        expect(file.is_file(), f"it wrote no result, exit code {answer.code}\n{answer.errors}")
        self._expect_pages(json.loads(file.read_text(encoding="utf-8")))
        answer.ended_with(0)

    def window_error(self) -> None:
        self._run_window("--no-such-option", unseen=True).ended_with(2)

    def _expect_pages(self, found: Mapping[str, Any]) -> None:
        expect(found["ok"], "; ".join(found["failures"]))
        pages = {language: set(names) for language, names in found["pages"].items()}
        expect(set(pages) == LANGUAGES, f"languages: {sorted(pages)}")
        expect(pages["ar"] == pages["en"], "not the same pages in both languages")
        expect(len(pages["en"]) >= FEWEST_PAGES, f"only {len(pages['en'])} pages")

    # --- finding ---

    def scan(self) -> None:
        self.planted = plant(self.media, self.made, self.parts)
        found = self._json("scan", str(self.media))
        expect(found["state"] == "done" and not found["errors"], f"scan: {found}")
        expect(found["by_type"] == self.planted.count, f"files found: {found['by_type']}")

    def migrations(self) -> None:
        """A package without the last one would work, and fail with the next version."""
        wanted = {file.stem for file in (ROOT / "src/mediasift/db/migrations").glob("*.sql")}
        with closing(sqlite3.connect(self.library / "library.db")) as library:
            rows = library.execute("SELECT version, name FROM schema_migrations").fetchall()
        done = {f"{version:04}_{name}" for version, name in rows}
        expect(done == wanted, f"not the same: {sorted(done ^ wanted)}")

    def exact(self) -> None:
        self._expect_groups(self._json("dupes", "--all"), self._planted.exact)

    def names(self) -> None:
        if self.installed != "bundle" and sys.platform == "win32":
            return  # there Python writes in the code page of the system unless told otherwise
        said = self._run("dupes", "--all").ended_with(0).text
        expect(ARABIC in said, f"an Arabic name is not in the output:\n{said}")

    def similar(self) -> None:
        document = self._json("similar", "--all")
        missed = {n: document["similar"][n] for n in ("unreadable", "unavailable")}
        expect(not any(missed.values()), f"pictures that were not compared: {missed}")
        self._expect_groups(document, self._planted.similar)

    def videos(self) -> None:
        self._expect_groups(self._json("videos", "--all"), self._planted.videos)

    def sounds(self) -> None:
        self._expect_groups(self._json("audio", "--all"), self._planted.sounds)

    # --- acting ---

    def suggestions(self) -> None:
        document = self._json("review", "--auto", "--all")
        self._expect_groups(document, self._planted.exact)
        for group in document["groups"]:
            kept = [file for file in group["files"] if file["decision"] == "keep"]
            removed = [file for file in group["files"] if file["decision"] == "remove"]
            expect(
                len(kept) == 1 and len(removed) == len(group["files"]) - 1,
                f"group {group['id']} keeps {len(kept)} and removes {len(removed)}",
            )

    def dry_run(self) -> None:
        before = files_in(self.media)
        document = self._json("apply")
        expect(document["dry_run"] is True, "it says it was no dry run")
        expect(len(document["plan"]["files"]) == len(self._planted.exact), "a wrong plan")
        expect(files_in(self.media) == before, "files were changed")

    def apply(self) -> None:
        self.before = files_in(self.media)
        plan = self._json("apply")["plan"]
        planned = {self._name(file["path"]) for file in plan["files"]}
        document = self._json("apply", "--yes")
        expect(document["state"] == "done", f"state {document['state']}: {document['problems']}")
        after = files_in(self.media)
        stayed = {name: file for name, file in after.items() if QUARANTINE not in name}
        wanted = {name: file for name, file in self.before.items() if name not in planned}
        expect(stayed == wanted, f"not only the planned files moved: {set(wanted) ^ set(stayed)}")
        for result in document["results"]:
            stored = self._name(result["stored"])
            expect(stored.startswith(QUARANTINE), f"moved to {stored}")
            original = self.before[self._name(result["path"])]
            expect(after.get(stored) == original, f"{stored} is not the file that was there")

    def undo(self) -> None:
        document = self._json("undo")
        expect(document["state"] == "done", f"state {document['state']}: {document['problems']}")
        after = files_in(self.media)
        stayed = {name: file for name, file in after.items() if QUARANTINE not in name}
        different = {n for n in self.before if stayed.get(n) != self.before[n]}
        expect(stayed == self.before, f"not as before: {different or set(stayed)}")

    def reports(self) -> None:
        page, table = self.made / "تقرير.html", self.made / "report.csv"
        self._json("report", "--html", str(page), "--csv", str(table))
        expect(ARABIC in page.read_text(encoding="utf-8"), "the page misses a file")
        with table.open(encoding="utf-8-sig", newline="") as lines:
            rows = list(csv.reader(lines))
        copies = sum(len(group) for group in self._planted.exact)
        expect(len(rows) == copies + 1, f"{len(rows)} lines in the table for {copies} files")

    def changed_file(self) -> None:
        plan = self._json("apply")["plan"]["files"]
        victim = Path(plan[0]["path"])
        content = b"somebody wrote something else here"
        victim.write_bytes(content)
        answer = self._run("--json", "apply", "--yes")
        expect(answer.code != 0, "it says that all went well")
        results = {file["path"]: file["state"] for file in answer.document(answer.code)["results"]}
        expect(results.get(plan[0]["path"]) not in (None, "done"), f"results: {results}")
        expect(victim.read_bytes() == content, "the changed file was moved or changed")

    def read_only(self) -> None:
        """A folder added as read-only: its copies are found and never planned."""
        archive = self.made.parent / "أرشيف read only"
        archive.mkdir()
        for name in ("one.jpg", "two.jpg"):
            shutil.copyfile(self.media / "alone.jpg", archive / name)
        before = files_in(archive)
        self._json("roots", "add", "--read-only", str(archive))
        self._json("scan")
        self._json("dupes", "--all")
        self._json("review", "--auto")
        answer = self._run("--json", "apply", "--yes")
        document = answer.document(answer.code)
        planned = [file["path"] for file in document["plan"]["files"]]
        inside = [path for path in planned if Path(path).is_relative_to(archive)]
        expect(not inside, f"planned although read-only: {inside}")
        expect(files_in(archive) == before, "files of the read-only folder were changed")

    def log(self) -> None:
        lines = (self.library / "mediasift.log").read_text(encoding="utf-8").splitlines()
        errors = [line for line in lines if " ERROR " in line or line.startswith("Traceback")]
        expect(not errors, "\n".join(errors[:5]))

    # --- helpers ---

    @property
    def _planted(self) -> Planted:
        assert self.planted is not None
        return self.planted

    def _run(self, *arguments: str, environment: Mapping[str, str] | None = None) -> Answer:
        return run([self.cli, *arguments], environment or self.environment, self.elsewhere)

    def _run_window(self, *arguments: str, unseen: bool = False) -> Answer:
        assert self.window is not None
        environment = dict(self.environment)
        if unseen:  # an error is said in a message box, which here nobody would close
            environment["QT_QPA_PLATFORM"] = "offscreen"
        detached = sys.platform == "win32"
        return run([self.window, *arguments], environment, self.elsewhere, detached=detached)

    def _json(self, *arguments: str) -> dict[str, Any]:
        return self._run("--json", *arguments).document()

    def _name(self, path: str) -> str:
        return Path(path).relative_to(self.media).as_posix()

    def _expect_groups(self, document: Mapping[str, Any], wanted: set[frozenset[str]]) -> None:
        found = {
            frozenset(self._name(file["path"]) for file in group["files"])
            for group in document["groups"]
        }
        lost = [sorted(group) for group in wanted - found]
        more = [sorted(group) for group in found - wanted]
        expect(found == wanted, f"groups that were not found: {lost}; not expected: {more}")


_SPY = """\
import ctypes, json, os, sys
folder = ""
if sys.platform == "win32":
    text = ctypes.create_unicode_buffer(4096)
    ctypes.windll.kernel32.GetDllDirectoryW(4096, text)
    folder = text.value
with open(sys.argv[1], "w", encoding="utf-8") as file:
    json.dump({"environment": dict(os.environ), "dll_folder": folder}, file)
print("ffmpeg version smoke")
"""


def _spying_tool(folder: Path, told: Path) -> Path:
    """A program in place of ffmpeg that writes its environment into ``told``."""
    script = folder / "spy.py"
    script.write_text(_SPY, encoding="utf-8")
    if sys.platform == "win32":
        # A copy of its content in the file would need the code page of the console.
        tool = folder / "ffmpeg.cmd"
        tool.write_text(f'@"{sys.executable}" "%~dp0spy.py" "%~dp0{told.name}"\r\n', "ascii")
    else:
        tool = folder / "ffmpeg"
        tool.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "{told}"\n', "utf-8")
        tool.chmod(0o755)
    return tool


def go(smoke: Smoke) -> bool:
    """Take every step and print a line for each. True when all are right."""
    right = True
    for name, step, needed in smoke.steps():
        began = time.monotonic()
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - whatever it is, it is the reason
            reason = str(exc) if isinstance(exc, Failed) else f"{type(exc).__name__}: {exc}"
            print(f"FAILED  {name}: {reason}", flush=True)
            right = False
            if needed:
                print("        The steps after it need this one: stopped here.", flush=True)
                return False
        else:
            print(f"ok      {name} ({time.monotonic() - began:.1f} s)", flush=True)
    return right


def parts_of(text: str) -> tuple[str, ...]:
    parts = tuple(part.strip() for part in text.split(",") if part.strip())
    for part in parts:
        if part not in PARTS:
            raise argparse.ArgumentTypeError(f"{part!r} is none of {', '.join(PARTS)}")
    return parts


def main(arguments: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Try a packaged or installed MediaSift.")
    parser.add_argument("--cli", required=True, help="the program mediasift")
    parser.add_argument("--window", help="the program mediasift-window")
    parser.add_argument("--expect", type=parts_of, default=(), help=", ".join(PARTS))
    parser.add_argument("--work", type=Path, help="folder for everything that is made")
    parser.add_argument("--keep", action="store_true", help="do not remove what was made")
    chosen = parser.parse_args(arguments)
    programs = [None if p is None else shutil.which(p) for p in (chosen.cli, chosen.window)]
    if programs[0] is None or (chosen.window and programs[1] is None):
        print(f"FAILED  there is no program {chosen.window if programs[0] else chosen.cli}")
        return 1
    if chosen.work is not None:
        chosen.work.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="mediasift-smoke-", dir=chosen.work)).resolve()
    cli, window = (p and str(Path(p).absolute()) for p in programs)
    try:
        right = go(Smoke(str(cli), window, chosen.expect, work))
    finally:
        if chosen.keep:
            print(f"Kept in {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    print("Everything works." if right else "It does NOT work.")
    return 0 if right else 1


if __name__ == "__main__":
    sys.exit(main())
