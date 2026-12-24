"""The build script and what it pins. The build itself runs in its own CI job."""

from __future__ import annotations

import importlib.util
import re
import sys
import tomllib
from pathlib import Path

import pytest

from mediasift import __version__
from tests.packaging.support import ROOT, load_script

build = load_script("build")
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PINS = (ROOT / "packaging" / "requirements.txt").read_text(encoding="utf-8")


def pinned() -> dict[str, str]:
    """Each pinned package with the lines that belong to it."""
    logical = re.sub(r"\\\n\s*", " ", PINS)
    lines = [line for line in logical.splitlines() if line and not line.startswith("#")]
    found: dict[str, str] = {}
    for line in lines:
        name = re.match(r"([a-z0-9-]+)==", line)
        assert name is not None, line
        found[name[1]] = found.get(name[1], "") + line
    return found


def normal(requirement: str) -> str:
    name = re.match(r"[A-Za-z0-9_.-]+", requirement)
    assert name is not None
    return re.sub(r"[-_.]+", "-", name[0]).lower()


def test_everything_the_program_needs_is_pinned() -> None:
    project = PROJECT["project"]
    extras = project["optional-dependencies"]
    needed = [*project["dependencies"], *extras["heic"], *extras["raw"], *extras["gui"]]
    assert {normal(requirement) for requirement in needed} | {"pyinstaller"} <= set(pinned())


def test_every_pin_has_hashes() -> None:
    assert all("--hash=sha256:" in line for line in pinned().values())


def test_nothing_under_the_gpl_is_pinned() -> None:
    assert not {"pillow-heif", "pyside6", "pyside6-addons", "mutagen"} & set(pinned())


def test_the_version_is_in_one_place() -> None:
    assert "version" not in PROJECT["project"] and PROJECT["project"]["dynamic"] == ["version"]
    source = ROOT / PROJECT["tool"]["hatch"]["version"]["path"]
    assert f'__version__ = "{__version__}"' in source.read_text(encoding="utf-8")


def test_the_programs_start_what_exists() -> None:
    project = PROJECT["project"]
    for target in (*project["scripts"].values(), *project["gui-scripts"].values()):
        module, _, function = target.partition(":")
        assert callable(getattr(importlib.import_module(module), function))


def test_nothing_of_this_computer_gets_into_the_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Java runtime on PATH once gave its copies of Windows' DLLs."""
    monkeypatch.setenv("PATH", "/some/java/bin")
    monkeypatch.setenv("PYTHONHOME", "/elsewhere")
    given = build.build_environment(Path("cache"))
    assert "java" not in given["PATH"] and "PYTHONHOME" not in given
    assert given["PYTHONPATH"] == str(ROOT / "src")
    assert given["PYINSTALLER_CONFIG_DIR"] == "cache"


def test_libraries_the_desktop_may_lack_are_missed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "_internal").mkdir()
    for name in build.DESKTOP_LIBRARIES:
        if name != "libxcb-cursor.so.0":
            (tmp_path / "_internal" / name).touch()
    monkeypatch.setattr(sys, "platform", "linux")
    assert build.missing_libraries(tmp_path) == ["libxcb-cursor0"]


@pytest.mark.skipif(sys.platform == "win32", reason="making links needs rights on Windows")
def test_a_link_to_nothing_is_noticed(tmp_path: Path) -> None:
    (tmp_path / "libQt.so").touch()
    (tmp_path / "good.so").symlink_to("libQt.so")
    (tmp_path / "dead.so").symlink_to("libGone.so")
    assert build.dead_links(tmp_path) == ["dead.so"]


@pytest.mark.gui
@pytest.mark.skipif(importlib.util.find_spec("PySide6") is None, reason="needs PySide6")
def test_icons_are_made_from_the_one_source(tmp_path: Path) -> None:
    from PIL import Image

    icons = load_script("icons")
    ico = icons.make_icons(tmp_path)
    with Image.open(ico) as image:
        assert image.info["sizes"] == {(size, size) for size in icons.ICO_SIZES}
    with Image.open(tmp_path / "mediasift-256.png") as image:
        assert image.size == (256, 256)
        blue = image.convert("RGBA").getpixel((20, 128))
        corner = image.convert("RGBA").getpixel((0, 0))
    assert blue == (0x0A, 0x58, 0xA6, 255) and corner[3] == 0  # type: ignore[index]
