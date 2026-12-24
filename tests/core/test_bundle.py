"""The environment that programs started by a packaged MediaSift get."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mediasift.core import bundle


@pytest.fixture
def packaged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This process as the start-up code of the package leaves it."""
    inside = tmp_path / "MediaSift" / "_internal"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(inside), raising=False)
    monkeypatch.setattr(bundle, "_forget_dll_folder", lambda: None)  # not of the test's process
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    monkeypatch.setenv("PYSIDE6_OPTION_PYTHON_ENUM", "True")
    monkeypatch.setenv("QT_PLUGIN_PATH", str(inside / "PySide6" / "plugins"))
    monkeypatch.setenv("QML2_IMPORT_PATH", str(inside / "PySide6" / "qml"))
    monkeypatch.setenv("LD_LIBRARY_PATH", str(inside))
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    folders = [str(inside), str(inside / "PySide6"), "/usr/bin", str(inside) + "-other"]
    monkeypatch.setenv("PATH", os.pathsep.join(folders))
    return inside


def test_outside_a_package_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/mine")
    monkeypatch.setenv("QT_PLUGIN_PATH", "/opt/plugins")
    before = dict(os.environ)
    bundle.prepare()
    assert not bundle.bundled() and bundle.folder() is None
    assert dict(os.environ) == before == bundle.child_environment()


def test_a_child_gets_nothing_of_the_package(packaged: Path) -> None:
    given = bundle.child_environment()
    assert bundle.bundled() and bundle.folder() == packaged
    assert "PYSIDE6_OPTION_PYTHON_ENUM" not in given
    assert given["PATH"].split(os.pathsep) == ["/usr/bin", str(packaged) + "-other"]
    for name in ("LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "_PYI_ARCHIVE_FILE"):
        assert name not in given
        assert name in os.environ  # asking changes nothing here


def test_the_first_library_path_comes_back(packaged: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{packaged}:/opt/mine")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/mine")
    given = bundle.child_environment()
    assert given["LD_LIBRARY_PATH"] == "/opt/mine"
    assert "LD_LIBRARY_PATH_ORIG" not in given


def test_the_process_itself_is_cleaned_once_and_for_all(
    packaged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What Qt starts by itself inherits from the process, not from ``child_environment``."""
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{packaged}:/opt/mine")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/mine")
    path = os.environ["PATH"]
    for _ in range(2):  # the second time there is no first value to go back to
        bundle.prepare()
        assert os.environ["LD_LIBRARY_PATH"] == "/opt/mine"
        assert bundle.child_environment()["LD_LIBRARY_PATH"] == "/opt/mine"
    assert not {"LD_LIBRARY_PATH_ORIG", "QT_PLUGIN_PATH", "_PYI_ARCHIVE_FILE"} & set(os.environ)
    assert os.environ["PATH"] == path  # Qt still needs it on Windows


def test_a_plugin_path_of_the_user_stays(packaged: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_PLUGIN_PATH", "/opt/plugins")
    assert bundle.child_environment()["QT_PLUGIN_PATH"] == "/opt/plugins"


@pytest.mark.skipif(sys.platform != "win32", reason="SetDllDirectoryW is a part of Windows")
def test_the_dll_folder_is_forgotten() -> None:
    import ctypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.SetDllDirectoryW(str(Path(sys.executable).parent))
    try:
        bundle._forget_dll_folder()
        text = ctypes.create_unicode_buffer(1024)
        kernel.GetDllDirectoryW(1024, text)
        assert text.value == ""
    finally:
        kernel.SetDllDirectoryW(None)


def test_a_program_without_a_console_can_print(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(sys, name, None)
    bundle.prepare()
    print("شاطئ", file=sys.stderr, flush=True)
    assert sys.stdin.read() == "" and sys.stderr.isatty() in (True, False)
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.close()


def test_streams_that_are_there_stay(monkeypatch: pytest.MonkeyPatch) -> None:
    before = sys.stdin, sys.stdout, sys.stderr
    bundle.prepare()
    assert (sys.stdin, sys.stdout, sys.stderr) == before
