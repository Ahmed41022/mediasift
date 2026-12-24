"""The smoke test itself: it passes with this checkout, and fails when something is wrong."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from functools import partial
from pathlib import Path

import pytest

from mediasift import __version__
from tests.packaging.support import ROOT, load_script

smoke = load_script("smoke")


def program(folder: Path, code: str) -> str:
    """A program that runs ``code`` with this Python, whatever the environment is."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "program.py"
    script.write_text(code, encoding="utf-8")
    if sys.platform == "win32":
        file = folder / "program.cmd"
        file.write_text(f'@"{sys.executable}" -X utf8 "%~dp0program.py" %*\r\n', "ascii")
    else:
        file = folder / "program"
        file.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', "utf-8")
        file.chmod(0o755)
    return str(file)


def checkout(folder: Path, before: str = "") -> str:
    """The command line of this checkout, after ``before`` changed something in it."""
    code = f"import sys\nsys.path.insert(0, {str(ROOT / 'src')!r})\n{before}\n"
    return program(folder, code + "from mediasift.cli.main import main\nmain()\n")


def available() -> list[str]:
    """Without the window and ffmpeg: they have tests of their own, and package.yml tries them."""
    return [
        name
        for name, modules in (("heic", ("pillow_heif", "pi_heif")), ("raw", ("rawpy",)))
        if all(importlib.util.find_spec(module) is not None for module in modules)
    ]


def lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


@pytest.fixture(autouse=True)
def offscreen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")


@pytest.mark.slow
def test_this_checkout_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli = checkout(tmp_path / "program")
    arguments = ["--cli", cli, "--expect", ",".join(available()), "--work", str(tmp_path / "work")]
    code = smoke.main(arguments)
    said = lines(capsys)
    assert code == 0, "\n".join(said)
    assert not [line for line in said if line.startswith("FAILED")]
    assert list((tmp_path / "work").iterdir()) == []  # it cleans up after itself


@pytest.mark.parametrize(
    ("damage", "steps"),
    [
        # The last migration is lost: everything works, until the next version.
        (
            "import mediasift.db.migrate as m\nold = m.load_migrations\n"
            "m.load_migrations = lambda: old()[:-1]",
            ["scan", "migrations"],
        ),
        # Undo puts files back with the time of now.
        (
            "import os\nimport mediasift.actions.undo as u\nold = u.undo\n"
            "def undo(*a, **k):\n"
            "    report = old(*a, **k)\n"
            "    import pathlib\n"
            "    [os.utime(p) for p in pathlib.Path(sys.argv[0]).parent.parent"
            ".rglob('*.jpg') if 'mediasift-smoke' in str(p)]\n"
            "    return report\n"
            "import mediasift.api as api\napi.undo_session = undo",
            ["scan", "exact", "suggestions", "apply", "undo"],
        ),
        # A picture library that is there and cannot read a thing.
        (
            "from mediasift.readers.image import PillowReader\n"
            "def fails(*a, **k):\n    raise ValueError('no codec')\n"
            "PillowReader.load_pixels = PillowReader.read_metadata = fails",
            ["scan", "similar"],
        ),
    ],
    ids=["migration", "undo", "pictures"],
)
def test_damage_is_noticed(tmp_path: Path, damage: str, steps: list[str]) -> None:
    """The last of ``steps`` fails, and none before it."""
    work = tmp_path / "mediasift-smoke"
    test = smoke.Smoke(checkout(tmp_path / "program", damage), None, (), work)
    for step in steps[:-1]:
        getattr(test, step)()
    with pytest.raises(smoke.Failed):
        getattr(test, steps[-1])()


def test_after_a_failed_step_the_others_are_still_taken(
    capsys: pytest.CaptureFixture[str],
) -> None:
    taken: list[str] = []

    def fails() -> None:
        taken.append("fails")
        raise KeyError("parts")

    class Steps:
        def steps(self) -> list[tuple[str, object, bool]]:
            good = partial(taken.append, "good")
            return [("a", fails, False), ("b", good, True), ("c", fails, True), ("d", good, True)]

    assert smoke.go(Steps()) is False
    assert taken == ["fails", "good", "fails"]
    assert "FAILED  a: KeyError: 'parts'" in lines(capsys)


def test_another_version_is_noticed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli = program(tmp_path / "program", "print('mediasift, version 0.0.1')")
    assert smoke.main(["--cli", cli, "--work", str(tmp_path)]) == 1
    assert __version__ in lines(capsys)[0]


def test_a_part_that_is_missing_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    told = {"installed": "bundle", "parts": {"heic": {"state": "missing", "detail": "gone"}}}
    code = f"import sys\nprint({json.dumps(told)!r} if 'doctor' in sys.argv else 'x {__version__}')"
    cli = program(tmp_path / "program", code)
    assert smoke.main(["--cli", cli, "--expect", "heic", "--work", str(tmp_path)]) == 1
    assert "heic is missing: gone" in "\n".join(lines(capsys))


def test_a_program_that_is_not_there(capsys: pytest.CaptureFixture[str]) -> None:
    assert smoke.main(["--cli", "no-such-program-anywhere"]) == 1
    assert "no-such-program-anywhere" in lines(capsys)[0]


def test_a_program_that_hangs_is_ended_with_its_children(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    child = f"import time\nwhile True: open({str(beat)!r}, 'a').write('.'); time.sleep(0.05)"
    cli = program(
        tmp_path / "program",
        f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {child!r}])",
    )
    began = time.monotonic()
    with pytest.raises(smoke.Failed, match="not over after"):
        smoke.run([cli], dict(os.environ), tmp_path, limit=5.0)
    assert time.monotonic() - began < 30
    size = beat.stat().st_size
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_a_traceback_is_a_failure_even_with_the_right_code() -> None:
    answer = smoke.Answer("x", 1, b"", b"Traceback (most recent call last):")
    with pytest.raises(smoke.Failed, match="traceback"):
        answer.ended_with(1)


def test_the_program_gets_no_help_from_this_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("PYTHONPATH", "PYTHONUTF8", "MEDIASIFT_HOME", "LD_LIBRARY_PATH", "VIRTUAL_ENV"):
        monkeypatch.setenv(name, "x")
    given = smoke.clean_environment(tmp_path)
    assert not [name for name in given if name.startswith(("PYTHON", "LD_", "VIRTUAL"))]
    assert given["MEDIASIFT_HOME"] == str(tmp_path / "library")
