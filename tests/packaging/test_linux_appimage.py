"""``packaging/linux``: what goes into the AppImage, with a made-up package and appimagetool."""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest

from tests.packaging.made_up import make_bundle

ROOT = Path(__file__).resolve().parents[2]
LINUX = ROOT / "packaging" / "linux"
DESKTOP = LINUX / "mediasift.desktop"
METAINFO = next(LINUX.glob("*.appdata.xml"))
ICON = ROOT / "src/mediasift/web/static/icon.svg"

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="shell scripts for Linux")


def _version() -> str:
    text = (ROOT / "src/mediasift/__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "(.+)"', text)
    assert found is not None
    return found[1]


def _desktop_entry() -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment, method-assign]
    parser.read(DESKTOP, encoding="utf-8")
    return dict(parser["Desktop Entry"])


def test_the_desktop_file_fits_the_window() -> None:
    entry = _desktop_entry()
    app = (ROOT / "src/mediasift/gui/app.py").read_text(encoding="utf-8")
    assert f'DESKTOP_FILE = "{DESKTOP.stem}"' in app
    assert entry["Icon"] == "mediasift"
    assert entry["Exec"] == "mediasift-window"
    assert entry["Terminal"] == "false"
    for key in ("Name[ar]", "Comment[ar]"):
        assert entry[key]
    assert re.search(r"[؀-ۿ]", entry["Comment[ar]"])


def test_the_description_names_the_desktop_file() -> None:
    component = ElementTree.parse(METAINFO).getroot()
    assert component.findtext("id") == METAINFO.name.removesuffix(".appdata.xml")
    assert component.findtext("launchable") == DESKTOP.name
    assert component.findtext("project_license") == "MIT"


@pytest.mark.skipif(shutil.which("appstreamcli") is None, reason="needs appstreamcli")
def test_the_description_is_valid() -> None:
    command = ["appstreamcli", "validate", "--no-net", str(METAINFO)]
    ended = subprocess.run(command, capture_output=True, text=True)
    assert ended.returncode == 0, ended.stdout


@linux_only
def test_the_programs_are_downloaded_in_ci_only(tmp_path) -> None:
    environment = {name: value for name, value in os.environ.items() if name != "CI"}
    ended = subprocess.run(
        ["bash", LINUX / "tools.sh", tmp_path / "tools"],
        env=environment,
        capture_output=True,
        text=True,
    )
    assert ended.returncode == 1
    assert "CI only" in ended.stderr
    assert not (tmp_path / "tools").exists()


class Build:
    """``build.sh`` on a made-up package, with a made-up appimagetool that writes down its call."""

    def __init__(self, folder: Path) -> None:
        self.bundle = make_bundle(folder / "a bundle صور" / "MediaSift", {}, windows=False)
        static = self.bundle / "_internal/mediasift/web/static"
        static.mkdir(parents=True)
        shutil.copy(ICON, static / "icon.svg")
        self.notices = self.bundle / "THIRD-PARTY-NOTICES.txt"
        self.notices.write_text(f"MediaSift {_version()}: notices\n", encoding="utf-8")
        self.out = folder / "out folder"
        self.called = folder / "called"
        self.tool = folder / "appimagetool"
        self.tool.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@" >"$CALLED"\n'
            'echo "ARCH=$ARCH VERSION=$VERSION" >>"$CALLED"\n'
            'for last; do :; done\necho made >"$last"\n',
            encoding="utf-8",
        )
        self.tool.chmod(0o755)

    def run(self) -> subprocess.CompletedProcess[str]:
        environment = {
            **os.environ,
            "APPIMAGETOOL": str(self.tool),
            "RUNTIME": "/the/runtime",
            "PYTHON": sys.executable,
            "CALLED": str(self.called),
            "QT_QPA_PLATFORM": "offscreen",
        }
        return subprocess.run(
            ["bash", LINUX / "build.sh", self.bundle, self.out],
            env=environment,
            capture_output=True,
            text=True,
        )


@pytest.fixture
def build(tmp_path) -> Build:
    pytest.importorskip("PySide6")
    return Build(tmp_path)


@linux_only
def test_the_appdir_has_all_it_needs(build) -> None:
    before = {file: file.read_bytes() for file in build.bundle.rglob("*") if file.is_file()}
    ended = build.run()
    assert ended.returncode == 0, ended.stderr
    appdir = build.out / "AppDir"
    share = appdir / "usr/share"
    assert os.access(appdir / "AppRun", os.X_OK)
    assert (appdir / "AppRun").read_bytes() == (LINUX / "AppRun").read_bytes()
    assert (appdir / "mediasift.desktop").resolve() == share / "applications/mediasift.desktop"
    assert (share / "metainfo" / METAINFO.name).read_bytes() == METAINFO.read_bytes()
    assert (share / "icons/hicolor/scalable/apps/mediasift.svg").read_bytes() == ICON.read_bytes()
    png = (share / "icons/hicolor/256x256/apps/mediasift.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[16:24] == (256).to_bytes(4) * 2
    assert (appdir / ".DirIcon").read_bytes() == png == (appdir / "mediasift.png").read_bytes()
    for name in ("mediasift", "mediasift-window"):
        assert (appdir / "usr/bin" / name).resolve() == appdir / "usr/lib/mediasift" / name
    notices = appdir / "usr/lib/mediasift/THIRD-PARTY-NOTICES.txt"
    assert "AppImage runtime" in notices.read_text(encoding="utf-8")
    # The package that was given is left as it was.
    after = {file: file.read_bytes() for file in build.bundle.rglob("*") if file.is_file()}
    assert after == before


@linux_only
def test_appimagetool_is_told_to_download_nothing(build) -> None:
    ended = build.run()
    assert ended.returncode == 0, ended.stderr
    image = build.out / f"MediaSift-{_version()}-x86_64.AppImage"
    assert ended.stdout.splitlines()[-1] == str(image)
    assert os.access(image, os.X_OK)
    called = build.called.read_text(encoding="utf-8").splitlines()
    assert called == [
        "--appimage-extract-and-run",
        "--no-appstream",
        "--runtime-file",
        "/the/runtime",
        str(build.out / "AppDir"),
        str(image),
        f"ARCH=x86_64 VERSION={_version()}",
    ]


@linux_only
@pytest.mark.parametrize(
    ("notices", "said"),
    [(None, "no licence notices"), ("MediaSift 0.0.0: notices\n", "not of version")],
)
def test_a_package_without_its_notices_is_refused(build, notices, said) -> None:
    if notices is None:
        build.notices.unlink()
    else:
        build.notices.write_text(notices, encoding="utf-8")
    ended = build.run()
    assert ended.returncode == 1
    assert said in ended.stderr
    assert not build.called.exists()


@linux_only
def test_an_appdir_that_is_there_is_not_written_into(build) -> None:
    (build.out / "AppDir").mkdir(parents=True)
    ended = build.run()
    assert ended.returncode == 1
    assert "exists already" in ended.stderr
    assert not list((build.out / "AppDir").iterdir())
