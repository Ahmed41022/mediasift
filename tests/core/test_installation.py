"""What MediaSift says about its own parts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from mediasift.api import installation_info
from mediasift.core import ffmpeg, installation
from mediasift.core.errors import ReaderError


@pytest.fixture(autouse=True)
def ffmpeg_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ffmpeg, "_settings", (None, None))
    monkeypatch.setattr(ffmpeg, "_found", None)


@pytest.fixture
def modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder on the module path."""
    monkeypatch.syspath_prepend(str(tmp_path))
    return tmp_path


@pytest.fixture
def packaged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_internal"), raising=False)


def test_a_library_that_loads(modules: Path) -> None:
    (modules / "ms_good.py").write_text("__version__ = '1.2'\n")
    part = installation.library_part("raw", "RAW", ["ms_none", "ms_good"], lambda _: "inner 3")
    assert (part.state, part.version, part.detail) == ("ready", "1.2", "ms_good, inner 3")


def test_a_library_that_is_not_installed() -> None:
    part = installation.library_part("raw", "RAW", ["ms_none"])
    assert part.state == "missing" and "rawpy" in part.advice


def test_a_library_that_is_there_and_does_not_load(modules: Path) -> None:
    (modules / "ms_bad.py").write_text("raise OSError('no such DLL')\n")
    part = installation.library_part("raw", "RAW", ["ms_bad"])
    assert part.state == "broken" and "no such DLL" in part.detail


def test_a_library_that_only_fails_when_asked(modules: Path) -> None:
    """``pi_heif`` imports without its native half and complains at the first call."""
    (modules / "ms_late.py").write_text("x = 1\n")
    part = installation.library_part("heic", "HEIC", ["ms_late"], lambda lib: str(lib.version()))
    assert part.state == "broken"


def test_in_a_package_a_missing_library_is_damage(packaged: None) -> None:
    part = installation.library_part("raw", "RAW", ["ms_none"])
    assert part.state == "broken" and part.advice == installation.INSTALL_AGAIN
    assert "pip" not in part.advice


def test_ffmpeg_that_is_not_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    parts = installation.tool_parts("", "")
    assert [part.state for part in parts] == ["missing", "missing"]
    assert all("FFmpeg" in part.advice for part in parts)


def test_ffmpeg_of_the_settings_that_is_not_there(tmp_path: Path) -> None:
    part = installation.tool_parts(str(tmp_path / "ffmpeg"), "")[0]
    assert part.state == "broken" and "config.toml" in part.advice


def test_ffmpeg_that_does_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(_tool: Path) -> str:
        raise ReaderError("it ended with code 3")

    monkeypatch.setattr(ffmpeg, "version", fails)
    monkeypatch.setattr(
        ffmpeg, "tools", lambda: ffmpeg.Tools(Path(sys.executable), Path(sys.executable))
    )
    part = installation.tool_parts("", "")[0]
    assert part.state == "broken" and "code 3" in part.detail


def test_a_program_that_is_no_ffmpeg() -> None:
    with pytest.raises(ReaderError):
        ffmpeg.version(Path(sys.executable))


def test_nothing_is_created(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    found = installation_info(folder)
    assert found.library == folder and not found.library_exists
    assert not folder.exists()
    assert found.installed == "package"


def test_damaged_settings_are_told(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text("[tools\n")
    found = installation_info(tmp_path)
    settings = next(part for part in found.parts if part.name == "settings")
    assert settings.state == "broken" and "config.toml" in settings.detail


def test_no_advice_names_a_package_that_is_not_ours() -> None:
    """MediaSift is not on PyPI. Advice to install it from there would hand people whatever a
    stranger put under that name."""
    source = Path(installation.__file__).parents[1]
    named = [
        file.name
        for file in source.rglob("*.py")
        for line in file.read_text(encoding="utf-8").splitlines()
        if "pip install" in line and "mediasift" in line.lower()
    ]
    assert not named
