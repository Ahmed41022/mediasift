"""Build the package: a folder with two programs that need nothing else installed.

    python packaging/build.py [--out FOLDER]

Run it with a Python that has exactly what ``packaging/requirements.txt`` lists, in a virtual
environment of its own: what else is installed could end up in the package. The result is
``FOLDER/MediaSift`` (``dist/MediaSift`` by default), printed on the last line.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

DESKTOP_LIBRARIES = {
    "libxcb-cursor.so.0": "libxcb-cursor0",
    "libxcb-icccm.so.4": "libxcb-icccm4",
    "libxcb-image.so.0": "libxcb-image0",
    "libxcb-keysyms.so.1": "libxcb-keysyms1",
    "libxcb-randr.so.0": "libxcb-randr0",
    "libxcb-render-util.so.0": "libxcb-render-util0",
    "libxcb-shape.so.0": "libxcb-shape0",
    "libxcb-xkb.so.1": "libxcb-xkb1",
    "libxkbcommon-x11.so.0": "libxkbcommon-x11-0",
    "libxkbcommon.so.0": "libxkbcommon0",
}
"""What Qt needs to open a window on Linux and a plain desktop may lack, with the Debian and
Ubuntu packages that have it. PyInstaller only warns when one is not on the build machine, and a
test on that machine cannot tell whether the package or the system has it."""


def build_environment(cache: Path) -> dict[str, str]:
    """The environment PyInstaller runs in: nothing of this computer that could get in.

    It takes a missing DLL from any folder on ``PATH``: on one computer a Java runtime's copies
    of Windows' own files ended up in the package. Its cache would go to the user's folders.
    """
    environment = {name: value for name, value in os.environ.items() if name[:6] != "PYTHON"}
    if sys.platform == "win32":
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        folders = [Path(sys.executable).parent, Path(sys.base_prefix), system / "System32", system]
    else:
        folders = [Path(folder) for folder in ("/usr/local/bin", "/usr/bin", "/bin", "/sbin")]
    environment["PATH"] = os.pathsep.join(str(folder) for folder in folders)
    environment["PYINSTALLER_CONFIG_DIR"] = str(cache)
    environment["PYTHONPATH"] = str(ROOT / "src")  # this checkout, not an installed MediaSift
    environment["PYTHONHASHSEED"] = "1"  # the same build twice gives the same archive
    return environment


def build(out: Path) -> Path:
    """Make the package under ``out`` and return its folder. An older one there is replaced."""
    from icons import make_icons

    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    make_icons(work / "icons")
    subprocess.run(
        [
            *(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean"),
            *("--distpath", str(out), "--workpath", str(work)),
            *(str(HERE / "mediasift.spec"), "--", str(work / "icons")),
        ],
        cwd=work,
        env=build_environment(work / "cache"),
        check=True,
    )
    bundle = out / "MediaSift"
    dead = dead_links(bundle)
    if dead:
        raise SystemExit(f"links to nothing in the package: {', '.join(dead)}")
    add_licence_notices(bundle)
    return bundle


def add_licence_notices(bundle: Path) -> None:
    """Every package that is given to others carries the licences of what is in it."""
    script = HERE / "notices.py"
    if not script.is_file():
        print("There are no licence notices: this package must not be given away", file=sys.stderr)
        return
    subprocess.run([sys.executable, str(script), str(bundle)], check=True)


def dead_links(bundle: Path) -> list[str]:
    """Links to something that is not in the package: it left out a file and not its link."""
    return sorted(
        file.relative_to(bundle).as_posix()
        for file in bundle.rglob("*")
        if file.is_symlink() and not file.exists()
    )


def missing_libraries(bundle: Path) -> list[str]:
    """The packages to install before building again, so that the window opens everywhere."""
    if sys.platform == "win32":
        return []
    inside = bundle / "_internal"
    return [package for name, package in DESKTOP_LIBRARIES.items() if not (inside / name).exists()]


def size_of(folder: Path) -> tuple[int, int]:
    """The number of files in ``folder`` and their bytes. A link counts as what it is."""
    sizes = [file.lstat().st_size for file in folder.rglob("*") if not file.is_dir()]
    return len(sizes), sum(sizes)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the package of MediaSift.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="default: dist")
    parser.add_argument(
        "--incomplete",
        action="store_true",
        help="for trying things out: go on when libraries of the desktop are missing here",
    )
    chosen = parser.parse_args()
    bundle = build(chosen.out.absolute())
    files, size = size_of(bundle)
    print(f"{files} files, {size / 1e6:.0f} MB", file=sys.stderr)
    missing = missing_libraries(bundle)
    if missing:
        print("The window would not open on every desktop. Install", *missing, file=sys.stderr)
        if not chosen.incomplete:
            sys.exit(1)
    print(bundle)


if __name__ == "__main__":
    main()
