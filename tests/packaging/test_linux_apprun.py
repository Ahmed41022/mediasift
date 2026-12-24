"""The start of the AppImage, ``packaging/linux/AppRun``, in an AppDir with stand-in programs."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LINUX = ROOT / "packaging" / "linux"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a shell script for Linux")

_PROGRAM = """\
#!{python}
import json, os, sys, time
told = os.environ.get("TOLD")
if told:
    with open(told, "w", encoding="utf-8") as file:
        json.dump({{"program": os.path.basename(sys.argv[0]), "arguments": sys.argv[1:],
                   "environment": dict(os.environ), "pid": os.getpid()}}, file)
print("said on the output")
print("said on the error output", file=sys.stderr)
time.sleep(float(os.environ.get("STAY", "0")))
sys.exit(int(os.environ.get("CODE", "0")))
"""

_REAL = """\
#!{python}
import sys
sys.path.insert(0, {source!r})
from mediasift.cli.main import main
main()
"""


def _appdir(folder: Path, program: str = _PROGRAM) -> Path:
    """An AppDir with a space and Arabic letters in its path."""
    appdir = folder / "App Dir صور"
    inside = appdir / "usr" / "lib" / "mediasift"
    inside.mkdir(parents=True)
    shutil.copy(LINUX / "AppRun", appdir / "AppRun")
    (appdir / "AppRun").chmod(0o755)
    text = program.format(python=sys.executable, source=str(ROOT / "src"))
    for name in ("mediasift", "mediasift-window"):
        (inside / name).write_text(text, encoding="utf-8")
        (inside / name).chmod(0o755)
    return appdir


def _started(
    command: Path, arguments: list[str], folder: Path, **environment: str
) -> dict[str, object]:
    told = folder / "told.json"
    given = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TOLD": str(told), **environment}
    subprocess.run([command, *arguments], env=given, check=True, capture_output=True)
    document: dict[str, object] = json.loads(told.read_text(encoding="utf-8"))
    return document


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--language", "ar"],
        ["--language=en"],
        ["--library", "/a folder/مكتبة"],
        ["--library=/a folder", "--language", "en"],
        ["--check", "/tmp/result.json"],
    ],
)
def test_no_arguments_or_those_of_the_window_open_the_window(arguments, tmp_path) -> None:
    told = _started(_appdir(tmp_path) / "AppRun", arguments, tmp_path)
    assert told["program"] == "mediasift-window"
    assert told["arguments"] == arguments


@pytest.mark.parametrize(
    "arguments",
    [
        ["scan", "/home/sara/My Pictures/صور العائلة"],
        ["--version"],
        ["--help"],
        ["--json", "doctor"],
        ["--library", "/a folder", "scan"],
        ["--library"],
        ["gui"],
        ["scan", "", "a  b", "*"],
    ],
)
def test_anything_else_is_the_command_line(arguments, tmp_path) -> None:
    told = _started(_appdir(tmp_path) / "AppRun", arguments, tmp_path)
    assert told["program"] == "mediasift"
    assert told["arguments"] == arguments


@pytest.mark.parametrize("name", ["mediasift", "mediasift-window"])
@pytest.mark.parametrize("arguments", [[], ["--library", "/x"], ["--version"]])
def test_a_link_with_the_name_of_a_program_is_that_program(name, arguments, tmp_path) -> None:
    appdir = _appdir(tmp_path)
    link = tmp_path / name
    link.symlink_to(appdir / "AppRun")
    assert _started(link, arguments, tmp_path)["program"] == name
    # In an AppImage the runtime starts AppRun itself and keeps the name in ARGV0.
    told = _started(appdir / "AppRun", arguments, tmp_path, ARGV0=f"/opt/my apps/{name}")
    assert told["program"] == name


def test_the_environment_is_passed_on_without_what_the_runtime_added(tmp_path) -> None:
    appdir = _appdir(tmp_path)
    own = {
        "LD_LIBRARY_PATH": "/opt/libraries of mine",
        "QT_PLUGIN_PATH": "/opt/plugins",
        "PYTHONUTF8": "1",
        "HOME": "/home/sara",
        "here": "kept",
        "mode": "kept",
    }
    added = {"ARGV0": "MediaSift.AppImage", "APPDIR": "/tmp/.mount_x", "APPIMAGE": "/x", "OWD": "/"}
    told = _started(appdir / "AppRun", ["--version"], tmp_path, **own, **added)
    expected = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TOLD": str(tmp_path / "told.json")}
    # The shell itself adds the folder it is in, which is true and harmless.
    assert {n: v for n, v in told["environment"].items() if n != "PWD"} == expected | own


def test_exit_code_output_and_signals_are_those_of_the_program(tmp_path) -> None:
    appdir = _appdir(tmp_path)
    given = {"PATH": "/usr/bin:/bin", "CODE": "5"}
    ended = subprocess.run([appdir / "AppRun", "scan"], env=given, capture_output=True)
    assert ended.returncode == 5
    assert ended.stdout == b"said on the output\n"
    assert ended.stderr == b"said on the error output\n"

    told = tmp_path / "told.json"
    given = {"PATH": "/usr/bin:/bin", "STAY": "30", "TOLD": str(told)}
    with subprocess.Popen(
        [appdir / "AppRun", "scan"],
        env=given,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as running:
        try:
            deadline = time.monotonic() + 20
            while not (told.is_file() and told.read_text(encoding="utf-8").endswith("}")):
                assert time.monotonic() < deadline, "the program did not start"
                time.sleep(0.05)
            # The same process: the shell is gone, so Ctrl+C and a kill reach the program.
            assert json.loads(told.read_text(encoding="utf-8"))["pid"] == running.pid
            running.send_signal(signal.SIGTERM)
            assert running.wait(20) == -signal.SIGTERM
        finally:
            running.kill()


def _environment_check(image: Path, folder: Path) -> subprocess.CompletedProcess[str]:
    """``environment.sh``, which the workflow runs on the real AppImage."""
    return subprocess.run(
        ["bash", LINUX / "environment.sh", image],
        env={**os.environ, "TMPDIR": str(folder)},
        capture_output=True,
        text=True,
    )


def test_ffmpeg_gets_the_environment_mediasift_was_started_with(tmp_path) -> None:
    """The real command line behind AppRun, and an ffmpeg that writes down its environment."""
    ended = _environment_check(_appdir(tmp_path, _REAL) / "AppRun", tmp_path)
    assert ended.returncode == 0, ended.stdout + ended.stderr


def test_an_added_variable_is_noticed(tmp_path) -> None:
    appdir = _appdir(tmp_path, _REAL)
    start = appdir / "AppRun"
    text = start.read_text(encoding="utf-8")
    changed = text.replace("exec ", "export LD_LIBRARY_PATH=$mediasift_here/usr/lib\nexec ")
    assert changed != text
    start.write_text(changed, encoding="utf-8")
    ended = _environment_check(start, tmp_path)
    assert ended.returncode == 1
    assert "LD_LIBRARY_PATH=" in ended.stdout
