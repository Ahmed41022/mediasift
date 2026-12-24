# PyInstaller: one folder with two programs that share everything in it.
#
#     python packaging/build.py
#
# runs it, with the folder of the icons after "--". What is left out below is left out because
# no part of MediaSift uses it; packaging/smoke.py checks that nothing needed is among it.

import os
import re
import sys
from pathlib import Path

from PyInstaller.depend.bindepend import get_imports
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"
ICONS = Path(sys.argv[1])
WINDOWS = sys.platform == "win32"
LINK = "SYMLINK"

VERSION = re.search(r'__version__ = "(.+)"', (SRC / "mediasift/__init__.py").read_text())[1]

# Every file beside the code: migrations, the phone's page, and whatever is added later.
datas = [
    (str(file), str(file.parent.relative_to(SRC)))
    for file in (SRC / "mediasift").rglob("*")
    if file.is_file() and file.suffix not in (".py", ".pyc") and file.name != "py.typed"
]

# The window and the readers' libraries are loaded by name, which PyInstaller cannot see.
hidden = [*collect_submodules("mediasift"), "pi_heif", "rawpy"]

excludes = [
    # Under the GPL, or tied to it. None is used; PyInstaller would take them from the system.
    "readline",
    "_gdbm",
    "dbm.gnu",
    "pillow_heif",  # brings x265; pi_heif only reads
    # Nothing here talks to the internet: the phone's page is plain HTTP in the local network.
    "ssl",
    "_ssl",
    # Never used.
    "multiprocessing",
    "tkinter",
    "_tkinter",
    "curses",
    "_curses",
    "_dbm",
    "pydoc",
    "doctest",
    "setuptools",
    "pkg_resources",
    "PIL.ImageTk",
    "PIL._imagingtk",
    "numpy.f2py",
    "PySide6.QtDBus",
    "PySide6.QtQml",
    "PySide6.QtQuick",
]

# By their place in the package.
UNUSED = re.compile(
    "|".join(
        (
            # A part of Windows 10 and later, and taken from whatever program is first on PATH.
            r"(api-ms-win-.*|ucrtbase)\.dll",
            # OpenGL in software, and Direct2D: a window of plain widgets paints with neither.
            r"PySide6/opengl32sw\.dll",
            r"PySide6/.*plugins/platforms/(lib)?q(direct2d|minimal|minimalegl|eglfs|linuxfb|vnc"
            r"|vkkhrdisplay)\b.*",
            r"PySide6/.*plugins/(egldeviceintegrations|generic|networkinformation|tls)/.*",
            r"PySide6/.*plugins/platforminputcontexts/.*virtualkeyboard.*",
            # Follows the look of GTK, and brings all of GTK with it.
            r"PySide6/.*plugins/platformthemes/libqgtk3\.so",
            # Only for drawing with OpenGL. Without them no graphics driver of the system is
            # loaded into the program, which could need newer libraries than the ones here.
            r"PySide6/.*plugins/(xcbglintegrations|wayland-graphics-integration-client)/.*",
            # Pictures are read by Pillow. Qt draws the icon and may be asked for a PNG or JPEG.
            r"PySide6/.*plugins/imageformats/(lib)?q(gif|icns|pdf|tga|tiff|wbmp|webp)\.(dll|so)",
            # Qt's own words, only for the languages the window has.
            r"PySide6/.*translations/(?!qtbase_(ar|en)\.qm$).*",
        )
    ),
    re.IGNORECASE,
)


def used(entries):
    return [entry for entry in entries if not UNUSED.fullmatch(entry[0].replace("\\", "/"))]


def reached(binaries):
    """Without the libraries that only something left out needed, such as those of GTK.

    Followed from what is loaded by its path or name: the modules, Qt's plugins, Python itself.
    """
    if WINDOWS:
        return binaries  # there everything lies in the folder of the wheel that needs it
    entries = {os.path.realpath(source): dest for dest, source, kind in binaries if kind != LINK}
    waiting = [
        os.path.realpath(source)
        for dest, source, kind in binaries
        if kind == "EXTENSION" or "/plugins/" in dest or dest.startswith("libpython")
    ]
    needed = set()
    while waiting:
        source = waiting.pop()
        if source not in needed:
            needed.add(source)
            found = [os.path.realpath(path) for _, path in get_imports(source) if path]
            waiting += [path for path in found if path in entries]
    kept = {entries[source] for source in needed if source in entries}
    left_out = sorted(set(entries.values()) - kept)
    print("Left out, as nothing left needs them:", ", ".join(left_out) or "none")
    return [
        entry for entry in binaries if (entry[1] if entry[2] == LINK else entry[0]) in kept
    ]


a = Analysis(
    [str(ROOT / "packaging/programs/cli.py"), str(ROOT / "packaging/programs/window.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
)
before = {entry[0] for entry in a.binaries}
a.binaries = reached(used(a.binaries))
gone = before - {entry[0] for entry in a.binaries}
# A link in the package has the place it points to as its source.
a.datas = [entry for entry in used(a.datas) if entry[2] != LINK or entry[1] not in gone]
pyz = PYZ(a.pure)

# A packaged Python does not look at PYTHONUTF8. Without it Arabic names in a pipe are "???".
options = [("X utf8=1", None, "OPTION")]


def about(name, what):
    """What Windows shows in the properties of the file."""
    if not WINDOWS:
        return None
    from PyInstaller.utils.win32 import versioninfo as info

    numbers = tuple(int(n) for n in re.findall(r"\d+", VERSION)[:3]) + (0,)
    texts = {
        "CompanyName": "Ahmed Ragab",
        "FileDescription": what,
        "FileVersion": VERSION,
        "InternalName": name,
        "LegalCopyright": "Copyright (c) 2026 Ahmed Ragab. MIT licence.",
        "OriginalFilename": f"{name}.exe",
        "ProductName": "MediaSift",
        "ProductVersion": VERSION,
    }
    strings = info.StringTable("040904B0", [info.StringStruct(*text) for text in texts.items()])
    return info.VSVersionInfo(
        ffi=info.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            info.StringFileInfo([strings]),
            info.VarFileInfo([info.VarStruct("Translation", [0x0409, 1200])]),
        ],
    )


def program(name, script, what, console):
    """One of the two programs: the shared parts, and only its own script."""
    other = {"cli": "window", "window": "cli"}[script]
    return EXE(
        pyz,
        [entry for entry in a.scripts if entry[0] != other],
        options,
        exclude_binaries=True,
        name=name,
        console=console,
        icon=str(ICONS / "mediasift.ico") if WINDOWS else None,
        version=about(name, what),
        upx=False,
    )


COLLECT(
    program("mediasift", "cli", "MediaSift (command line)", console=True),
    program("mediasift-window", "window", "MediaSift", console=False),
    a.binaries,
    a.datas,
    name="MediaSift",
    upx=False,
)
