"""The licence notices: nothing unknown gets into a package, and the notice says what is true."""

from __future__ import annotations

import struct
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.packaging.made_up import DLL, SO, make_bundle, program

import notices  # isort: skip
import pyi_archive  # isort: skip

TABLE = """
allowed = ["MIT", "LGPL-3.0-only", "Zlib", "GPL-2.0-or-later"]

[[refused]]
files = ["libreadline*"]
packages = ["readline"]
why = "GNU Readline is under the GPL"

[[component]]
name = "Pictures"
version = "dist:pictures"
reviewed = ["1.0", "1.1"]
licences = ["MIT"]
copyright = "Copyright (c) 2020 Someone"
home = "https://pictures.example"
source = "https://pictures.example/{version}/"
files = ["pictures/*.dll", "pictures/*.so"]
packages = ["pictures"]
texts = ["dist:pictures"]

  [[component.parts]]
  name = "zlib"
  systems = ["windows"]
  version = "1.3"
  licences = ["Zlib"]
  copyright = "Copyright (C) Jean-loup Gailly and Mark Adler"
  home = "https://zlib.net"

[[component]]
name = "Decoder (reads pictures)"
version = "probe:decoder"
licences = ["LGPL-3.0-only"]
copyright = "Copyright (c) 2021 Somebody Else"
home = "https://decoder.example"
source = "https://decoder.example/{version}.tar.gz"
files = ["libdecoder-*.dll"]
texts = ["kept:LGPL-3.0.txt", "kept:GPL-3.0.txt"]
lgpl = true

[[component]]
name = "GNU Readline"
version = "8"
licences = ["GPL-2.0-or-later"]
copyright = "Copyright (C) Free Software Foundation, Inc."
home = "https://readline.example"
files = ["libreadline.so.*"]

[[component]]
name = "GLib (Ubuntu)"
version = "ubuntu"
licences = ["MIT"]
copyright = "Copyright (c) 1995 Many"
home = "https://glib.example"
files = ["libglib.so.*", "libgio.so.*", "libother.so.*"]

[[component]]
name = "AppImage runtime"
appimage = true
licences = ["MIT"]
copyright = "Copyright (c) 2004 probonopd"
home = "https://runtime.example"
texts = ["kept:appimage-runtime.txt"]
"""


class Made:
    """What is installed on a made-up machine."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.versions = {"pictures": "1.0"}
        self.licences = {"pictures": {"LICENSE": "Pictures: do what you like.\n"}}
        self.found = {"decoder": "2.5"}

    def version(self, distribution: str) -> str:
        return self.versions[distribution]

    def texts(self, distribution: str) -> dict[str, str]:
        return self.licences.get(distribution, {})

    def python_text(self) -> str:
        return "The licence of Python\n"

    def probe(self, name: str) -> str:
        return self.found[name]

    def original(self, name: str) -> Path | None:
        file = self.folder / name
        return file if file.is_file() else None

    def system_package(self, name: str) -> notices.SystemPackage:
        source = "other" if "other" in name else "glib2.0"
        text = f"{source}: see /usr/share/common-licenses/LGPL-2.1.\n"
        return notices.SystemPackage(name, source, "2.72-1ubuntu1", text)

    def common_text(self, name: str) -> str:
        return f"The text of {name}\n"


FILES = {"pictures/read.dll": DLL + b"1", "libdecoder-7f.dll": DLL + b"2"}


@pytest.fixture
def machine(tmp_path: Path) -> Made:
    return Made(tmp_path / "installed")


@pytest.fixture
def run(tmp_path: Path, machine: Made):
    """Make a package of ``files``, install the same files, and run the script on it."""
    table = tmp_path / "components.toml"
    table.write_text(TABLE, encoding="utf-8")

    def _run(files: dict[str, bytes], *, text: str = TABLE, windows: bool = True, **options):
        table.write_text(text, encoding="utf-8")
        packages = options.pop("packages", ())
        bundle = make_bundle(tmp_path / "صور test", files, packages=packages, windows=windows)
        for name, data in files.items():
            file = machine.folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            if not file.exists():
                file.write_bytes(data)
        problems = notices.add_notices(bundle, installed=machine, table_file=table, **options)
        return bundle, problems

    return _run


def _refuses(run, files: dict[str, bytes], *said: str, **options) -> None:
    bundle, problems = run(files, **options)
    assert len(problems) == 1, problems
    for words in said:
        assert words in problems[0]
    assert not (bundle / notices.NOTICE).exists()
    assert not (bundle / notices.TEXTS).exists()


def test_a_known_package_gets_its_notices(run) -> None:
    bundle, problems = run(FILES, packages=("pictures",))
    assert problems == []
    notice = (bundle / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    assert "Pictures 1.0\n    Licence:    MIT\n" in notice
    assert "https://pictures.example/1.0/" in notice
    assert "https://decoder.example/2.5.tar.gz" in notice
    assert "+ zlib 1.3: Zlib." in notice
    assert "LIBRARIES YOU MAY REPLACE (LGPL)" in notice
    assert "Readline" not in notice
    assert "AppImage" not in notice
    assert (bundle / "LICENSE.txt").read_text(encoding="utf-8").startswith("MIT License")
    texts = {file.name for file in (bundle / "licenses").iterdir()}
    assert texts == {"pictures.txt", "LGPL-3.0.txt", "GPL-3.0.txt"}
    for line in notice.splitlines():
        assert len(line) <= notices.WIDTH, line


def test_every_text_the_notice_names_is_there(run) -> None:
    bundle, _ = run(FILES)
    notice = (bundle / notices.NOTICE).read_text(encoding="utf-8")
    named = [word.strip(",.") for word in notice.split() if word.startswith("licenses/")]
    assert named
    for name in named:
        if name != "licenses/LGPL-2.1.txt":  # named in the general part, not used by this table
            assert (bundle / name).is_file(), name


def test_the_package_built_again_gets_the_same_notices(run, machine, tmp_path) -> None:
    bundle, _ = run(FILES)
    first = (bundle / notices.NOTICE).read_bytes()
    (bundle / "licenses" / "old.txt").write_text("from an older version")
    table = tmp_path / "components.toml"
    assert notices.add_notices(bundle, installed=machine, table_file=table) == []
    assert (bundle / notices.NOTICE).read_bytes() == first
    assert not (bundle / "licenses" / "old.txt").exists()


def test_an_unknown_library_stops_the_build(run) -> None:
    _refuses(run, {**FILES, "strange.dll": DLL}, "strange.dll", "no known component")


def test_a_program_file_is_recognised_without_its_ending(run) -> None:
    _refuses(run, {**FILES, "data/table.bin": SO}, "data/table.bin")


def test_a_library_in_another_folder_is_not_known(run) -> None:
    _refuses(run, {**FILES, "pictures/more/read.dll": DLL}, "pictures/more/read.dll")


def test_an_unknown_python_package_stops_the_build(run) -> None:
    _refuses(run, FILES, "Python package surprise", packages=("pictures", "surprise"))


def test_readline_is_refused_whatever_the_table_says(run) -> None:
    _refuses(run, {"libreadline.so.8": SO}, "libreadline.so.8", "GPL", windows=False)
    assert 'files = ["libreadline.so.*"]' in TABLE  # the table does know it, and allows the GPL


def test_a_refused_python_package(run) -> None:
    _refuses(run, FILES, "Python package readline", "GPL", packages=("readline",))


def test_a_licence_that_is_not_on_the_list(run) -> None:
    text = TABLE.replace('allowed = ["MIT", "LGPL-3.0-only", ', 'allowed = ["MIT", ')
    _refuses(run, FILES, "Decoder", "may not ship the licence LGPL-3.0-only", text=text)


def test_a_part_inside_with_a_licence_that_is_not_on_the_list(run) -> None:
    text = TABLE.replace('  licences = ["Zlib"]', '  licences = ["AGPL-3.0-only"]')
    _refuses(run, FILES, "zlib", "AGPL-3.0-only", text=text)


def test_a_missing_licence_text(run, machine) -> None:
    machine.licences.clear()
    _refuses(run, FILES, "Pictures", "no licence text")


def test_a_missing_kept_text(run) -> None:
    text = TABLE.replace("kept:LGPL-3.0.txt", "kept:lost.txt")
    _refuses(run, FILES, "Decoder", "lost.txt", text=text)


def test_a_version_nobody_has_looked_at(run, machine) -> None:
    machine.versions["pictures"] = "2.0"
    _refuses(run, FILES, "Pictures", "nobody has looked at what version 2.0 contains")


def test_the_versions_are_those_of_the_files_in_the_package(run, machine) -> None:
    """Run with another Python, the script would name versions that are not in the package."""
    file = machine.folder / "pictures" / "read.dll"
    file.parent.mkdir(parents=True)
    file.write_bytes(DLL + b"another build")
    _refuses(run, FILES, "Pictures", "is not the file that is installed here")


def test_a_library_that_is_not_installed_here(run, machine, monkeypatch) -> None:
    monkeypatch.setattr(machine, "original", lambda name: None)
    _, problems = run(FILES)
    assert len(problems) == 2  # both components, not only the first


def test_libraries_of_the_system(run) -> None:
    files = {"libglib.so.0": SO + b"1", "libgio.so.0": SO + b"2", "libother.so.1": SO + b"3"}
    bundle, problems = run(files, windows=False)
    assert problems == []
    notice = (bundle / notices.NOTICE).read_text(encoding="utf-8")
    assert "GLib: glib2.0 (Ubuntu) 2.72-1ubuntu1" in notice
    assert "https://launchpad.net/ubuntu/+source/glib2.0/2.72-1ubuntu1" in notice
    assert "Files:      libgio.so.0, libglib.so.0\n" in notice
    assert "Files:      libother.so.1\n" in notice
    assert "LGPL-2.1     licenses/ubuntu/common/LGPL-2.1.txt" in notice
    assert (bundle / "licenses/ubuntu/common/LGPL-2.1.txt").read_text() == "The text of LGPL-2.1\n"
    assert "zlib" not in notice  # a part that is there on Windows only


def test_the_same_text_is_kept_once() -> None:
    texts = notices.Texts()
    assert texts.add("a.txt", "One  text\n") == "a.txt"
    assert texts.add("b.txt", "One\ntext") == "a.txt"
    assert texts.add("a.txt", "Another") == "a-2.txt"
    assert len(texts.files) == 2


def test_the_start_of_an_appimage_is_added_once(run, tmp_path) -> None:
    bundle, _ = run({"pictures/read.so": SO}, windows=False)
    before = (bundle / notices.NOTICE).read_text(encoding="utf-8")
    table = tmp_path / "components.toml"
    # No made-up machine here: this must work where nothing is installed.
    assert notices.add_notices(bundle, appimage=True, table_file=table) == []
    once = (bundle / notices.NOTICE).read_text(encoding="utf-8")
    assert once.startswith(before.rstrip("\n"))
    assert "AppImage runtime" in once
    assert "licenses/appimage-runtime.txt" in once
    assert (bundle / "licenses" / "appimage-runtime.txt").is_file()
    assert (bundle / "licenses" / "pictures.txt").is_file()
    assert notices.add_notices(bundle, appimage=True, table_file=table) == []
    assert (bundle / notices.NOTICE).read_text(encoding="utf-8") == once


def test_an_appimage_with_an_unknown_library(run, tmp_path) -> None:
    bundle, _ = run({"pictures/read.so": SO}, windows=False)
    (bundle / "_internal" / "late.so").write_bytes(SO)
    table = tmp_path / "components.toml"
    problems = notices.add_notices(bundle, appimage=True, table_file=table)
    assert len(problems) == 1
    assert "late.so" in problems[0]


def test_a_program_beside_ours(run, tmp_path, machine) -> None:
    bundle, _ = run(FILES)
    (bundle / "helper.exe").write_bytes(DLL)
    table = tmp_path / "components.toml"
    problems = notices.add_notices(bundle, installed=machine, table_file=table)
    assert problems == ["helper.exe: a program that does not belong in the package"]


def test_a_folder_that_is_no_package(tmp_path) -> None:
    problems = notices.add_notices(tmp_path)
    assert len(problems) == 1
    assert "not a package" in problems[0]


@pytest.mark.skipif(sys.platform == "win32", reason="links need rights on Windows")
def test_links(run, tmp_path, machine) -> None:
    """A link inside is another name for a file; one that leads outside breaks elsewhere."""
    bundle, _ = run({"pictures/read.so": SO}, windows=False)
    (bundle / "_internal" / "libread.so").symlink_to("pictures/read.so")
    table = tmp_path / "components.toml"
    assert notices.add_notices(bundle, installed=machine, table_file=table) == []
    (bundle / "_internal" / "libc.so.6").symlink_to("/etc/passwd")
    problems = notices.add_notices(bundle, installed=machine, table_file=table)
    assert problems == ["_internal/libc.so.6: a link to something outside the package"]


def test_libraw_with_parts_under_the_gpl(monkeypatch) -> None:
    flags = {"DEMOSAIC_PACK_GPL2": False, "DEMOSAIC_PACK_GPL3": False, "LCMS": True}
    rawpy = SimpleNamespace(flags=flags, libraw_version=(0, 22, 2))
    monkeypatch.setitem(sys.modules, "rawpy", rawpy)
    assert notices.ThisPython().probe("libraw") == "0.22.2"
    flags["DEMOSAIC_PACK_GPL2"] = True
    with pytest.raises(notices.NoticeError, match="DEMOSAIC_PACK_GPL2"):
        notices.ThisPython().probe("libraw")


def test_this_python() -> None:
    python = notices.ThisPython()
    assert python.version("click")
    assert any("LICENSE" in name for name in python.texts("click"))
    assert "PYTHON SOFTWARE FOUNDATION LICENSE" in python.python_text()
    assert python.probe("python") == ".".join(str(n) for n in sys.version_info[:3])
    for name in ("sqlite", "zlib", "openssl", "expat"):
        assert python.probe(name)[0].isdigit()
    with pytest.raises(notices.NoticeError, match="not installed"):
        python.version("no-such-package")


def test_the_version_inside_a_windows_file() -> None:
    info = struct.pack("<IIII", 0xFEEF04BD, 0x10000, 14 << 16 | 44, 35211 << 16)
    assert notices.file_version(DLL + info) == "14.44.35211.0"
    with pytest.raises(notices.NoticeError):
        notices.file_version(DLL)


@pytest.mark.parametrize(
    ("path", "pattern", "fits"),
    [
        ("PySide6/VCRUNTIME140.dll", "pyside6/vcruntime140*.dll", True),
        ("a/b/c.so", "a/*.so", False),
        ("numpy/x.so", "numpy/**/*.so", True),
        ("numpy/a/b/x.so", "numpy/**/*.so", True),
        ("numpy.libs/x.so", "numpy/**/*.so", False),
        ("qpdf.dll", "q[!p]*.dll", False),
    ],
)
def test_patterns(path: str, pattern: str, fits: bool) -> None:
    assert notices.matches(path, pattern) is fits


# --- the archive in a program


def test_reading_the_archive_of_a_program() -> None:
    data = program({"mediasift.api": b"code"}, {"cli": b"start"})
    entries = {entry.name: entry for entry in pyi_archive.read_archive(data)}
    assert entries["mediasift.api"].data == b"code"
    assert entries["cli"].is_script
    assert not entries["mediasift.api"].is_script


@pytest.mark.parametrize("cut", [slice(100, None), slice(None, -40)])
def test_a_damaged_archive(cut: slice) -> None:
    data = program({"mediasift.api": b"code" * 50}, {"cli": b"start"})
    with pytest.raises(pyi_archive.ArchiveError):
        list(pyi_archive.read_archive(data[cut]))


# --- the real table

REAL = {
    "windows": """
        python3.dll python313.dll _ssl.pyd _sqlite3.pyd select.pyd libcrypto-3.dll libssl-3.dll
        libffi-8.dll sqlite3.dll VCRUNTIME140.dll VCRUNTIME140_1.dll PySide6/MSVCP140_2.dll
        shiboken6/VCRUNTIME140_1.dll numpy.libs/msvcp140-a4c2.dll rawpy/VCOMP140.DLL rawpy/raw_r.dll
        rawpy/_rawpy.cp313-win_amd64.pyd PIL/_imaging.cp313-win_amd64.pyd PySide6/Qt6Core.dll
        PySide6/QtNetwork.pyd PySide6/pyside6.abi3.dll shiboken6/Shiboken.pyd PySide6/opengl32sw.dll
        PySide6/plugins/platforms/qwindows.dll PySide6/plugins/imageformats/qjpeg.dll
        PySide6/plugins/tls/qopensslbackend.dll libheif-7512.dll libde265-0-aa06.dll
        libgcc_s_seh-1-70f4.dll libstdc++-6-110c.dll libwinpthread-1-1be1.dll
        _pi_heif.cp313-win_amd64.pyd numpy/random/mtrand.cp313-win_amd64.pyd
        numpy.libs/libscipy_openblas64_-63c8.dll
    """,
    "linux": """
        libpython3.13.so.1.0 python3.13/lib-dynload/_ssl.cpython-313-x86_64-linux-gnu.so
        PySide6/Qt/lib/libQt6XcbQpa.so.6 PySide6/Qt/lib/libQt6WaylandClient.so.6
        PySide6/Qt/lib/libicudata.so.73 PySide6/Qt/plugins/platforms/libqxcb.so
        PySide6/Qt/plugins/platformthemes/libqxdgdesktopportal.so PySide6/libpyside6.abi3.so.6.12
        PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so shiboken6/Shiboken.abi3.so
        pillow.libs/libjpeg-6dc8.so.62.4.0 pi_heif.libs/libheif-7a3e.so.1.23.0 rawpy/libraw_r.so.25
        pi_heif.libs/libde265-90fb.so.0.2.0 rawpy.libs/libgomp-962b.so.1.0.0
        rawpy.libs/libjasper-5b68.so.7.0.0 rawpy.libs/liblcms2-ff8c.so.2.0.10 libxcb-icccm.so.4
        libxcb-cursor.so.0 libxkbcommon-x11.so.0 libX11-xcb.so.1 libglib-2.0.so.0 libpcre.so.3
        libssl.so.3 libz.so.1 libbz2.so.1.0 libsystemd.so.0 libstdc++.so.6 libexpat.so.1
        _pi_heif.cpython-313-x86_64-linux-gnu.so numpy.libs/libscipy_openblas64_-4b78.so
    """,
}


@pytest.fixture(params=["windows", "linux"])
def real(request) -> tuple[str, notices.Table]:
    return request.param, notices.read_table(notices.COMPONENTS, request.param)


def test_the_real_table_knows_the_real_files(real) -> None:
    system, table = real
    bundle = notices.Bundle(Path(), system, programs=REAL[system].split())
    bundle.packages = {"PIL", "numpy", "rich", "click", "pyimod01_archive", "pyi_rth_pyside6"}
    found = notices.find_components(bundle, table)
    assert found.problems == []


@pytest.mark.parametrize(
    "name",
    [
        "libreadline.so.8",
        "python3.13/lib-dynload/readline.cpython-313-x86_64-linux-gnu.so",
        "libgdbm.so.6",
        "libx265-199.dll",
        "pi_heif.libs/libx265-1a2b.so.199",
        "libx264-164.dll",
        "ffmpeg.exe",
        "avcodec-61.dll",
        "_pillow_heif.cp313-win_amd64.pyd",
        "PySide6/Qt6VirtualKeyboard.dll",
        "PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
        "PySide6/Qt/lib/libQt6WaylandCompositor.so.6",
        "ucrtbase.dll",
        "api-ms-win-crt-heap-l1-1-0.dll",
    ],
)
def test_the_real_table_refuses(real, name: str) -> None:
    system, table = real
    found = notices.find_components(notices.Bundle(Path(), system, programs=[name]), table)
    assert len(found.problems) == 1
    assert "must not be in the package" in found.problems[0]


def test_the_real_table_is_in_order(real) -> None:
    _, table = real
    names = [component.name for component in table.components]
    assert len(names) == len(set(names))
    for component in table.components:
        assert component.copyright, component.name
        assert component.home.startswith("http"), component.name
        for owner in (component, *component.parts):
            assert owner.licences, owner.name
            assert set(owner.licences) <= table.allowed, owner.name
        if any("LGPL" in licence for licence in component.licences):
            assert component.lgpl, f"{component.name}: users may replace it, the notice must say so"
            assert component.source or component.is_from_system, component.name


def test_only_texts_that_are_used_are_kept(real) -> None:
    data = tomllib.loads(notices.COMPONENTS.read_text(encoding="utf-8"))
    used = {
        text.removeprefix("kept:")
        for component in data["component"]
        for text in component.get("texts", ())
        if text.startswith("kept:")
    }
    assert used == {file.name for file in notices.KEPT_TEXTS.iterdir()}


def test_no_licence_of_the_gpl_without_an_exception_is_allowed(real) -> None:
    _, table = real
    for licence in table.allowed:
        assert "AGPL" not in licence
        if licence.startswith("GPL"):
            assert " WITH " in licence
