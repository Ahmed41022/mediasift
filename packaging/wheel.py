"""Build the Python packages of MediaSift, check them, and try the wheel as a user would.

    python packaging/wheel.py tools FILE         write the pinned build tools as requirements
    python packaging/wheel.py build [--out DIR]  make the wheel and the sdist and check them
    python packaging/wheel.py try WHEEL          install it in new virtual environments and use it

``build`` needs a Python with exactly the build tools: ``tools`` writes them for
``pip install --require-hashes -r FILE``. ``try`` needs the Python of the checkout with its
``dev`` extra, which makes the media. Nothing is uploaded anywhere.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import release_check  # noqa: E402
import smoke  # noqa: E402

EXTRAS = "heic,raw,gui"
EVERYTHING = "heic,raw,window,ffmpeg"

TOOLS = {
    "build": ("1.6.1", "ecd351a4be9d35a9eaaba244a7687143c9c7d4aea6ac964e7e7ddab20cbcf4e7"),
    "colorama": ("0.4.6", "4f1d9991f5acc0ca119f9d443620b77f9d6b33703e51011c16baf57afb285fc6"),
    "hatchling": ("1.33.0", "415290b84f464d2884303fca8974d38e7b85579069fab02a15db0828fbb1446d"),
    "packaging": ("26.4", "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2"),
    "pathspec": ("1.1.1", "a00ce642f577bf7f473932318056212bc4f8bfdf53128c78bbd5af0b9b20b189"),
    "pluggy": ("1.7.0", "7dd7b0d8832ba3cb632c306926ded123429211b83641b35dc5c41ad2d34f9bec"),
    "pyproject-hooks": (
        "1.3.3",
        "5fc53fdac9f7bd63fbcdc868fb5f90b4784d78a53a3d3388cd738b807441a20b",
    ),
    "tomlkit": ("0.15.3", "a83ce6de3b648e68dd9b50aabadad749ba823eb58b1d026f3c0a283c4767a9c1"),
    "trove-classifiers": (
        "2026.9.21.13",
        "8b1ff4f9c191b1040b71c37f1e445ab99732911e3cd91de52838453a854d7a17",
    ),
}
"""Everything ``build`` runs: build, the backend hatchling and what the two need, each a wheel of
pure Python with its SHA-256, the same on both systems. They are all given, so that none is chosen
by the day the package is built."""


def requirements() -> str:
    """The build tools as a requirements file with hashes."""
    return "".join(
        f"{name}=={version} --hash=sha256:{digest}\n"
        for name, (version, digest) in sorted(TOOLS.items())
    )


def _environment() -> dict[str, str]:
    """This environment without what would make Python look elsewhere for its modules."""
    return {name: value for name, value in os.environ.items() if name[:6] != "PYTHON"}


def _run(command: Sequence[str | Path], folder: Path) -> None:
    subprocess.run(command, cwd=folder, env=_environment(), check=True)


# --------------------------------------------------------------------------- building


def build(out: Path) -> list[Path]:
    """Make the wheel and the sdist in ``out`` and return them, after looking into both."""
    out.mkdir(parents=True, exist_ok=True)
    version = release_check.source_version(ROOT)
    wheel = out / f"mediasift-{version}-py3-none-any.whl"
    sdist = out / f"mediasift-{version}.tar.gz"
    _build("--sdist", ROOT, out)
    _build("--wheel", ROOT, out)
    with tempfile.TemporaryDirectory(prefix="from-sdist-", dir=out) as work:
        with tarfile.open(sdist) as source:
            source.extractall(work, filter="data")
        _build("--wheel", Path(work) / f"mediasift-{version}", Path(work))
        differences = different_members(wheel, Path(work) / wheel.name)
    problems = [f"the wheel made from the sdist differs in {name}" for name in differences]
    problems += release_check.check_release([wheel, sdist])
    if problems:
        raise SystemExit("\n".join(problems))
    return [wheel, sdist]


def _build(kind: str, source: Path, out: Path) -> None:
    # Without isolation: that would fetch whatever hatchling is newest.
    command: list[str | Path] = [sys.executable, "-m", "build", "--no-isolation", kind]
    command += ["--outdir", out, source]
    _run(command, out)


def different_members(one: Path, other: Path) -> list[str]:
    """The names of the files that are not in both wheels with the same content."""
    first, second = (
        {member.name: member.read() for member in release_check.members(wheel)}
        for wheel in (one, other)
    )
    return sorted(n for n in first.keys() | second.keys() if first.get(n) != second.get(n))


# --------------------------------------------------------------------------- trying


def new_environment(folder: Path, requirement: str) -> Path:
    """A virtual environment with nothing but ``requirement``. Returns its folder of programs."""
    _run([sys.executable, "-m", "venv", folder], folder.parent)
    programs = folder / ("Scripts" if sys.platform == "win32" else "bin")
    pip: list[str | Path] = [programs / "python", "-m", "pip", "--disable-pip-version-check"]
    _run([*pip, "install", "--only-binary", ":all:", requirement], folder.parent)
    return programs


def _program(folder: Path, name: str) -> str:
    return str(folder / (f"{name}.exe" if sys.platform == "win32" else name))


def try_with_extras(wheel: Path, work: Path, expected: str) -> None:
    """The whole smoke test on an installation with the window, HEIC and RAW."""
    programs = new_environment(work / "with extras", f"mediasift[{EXTRAS}] @ {wheel.as_uri()}")
    command: list[str | Path] = [sys.executable, HERE / "smoke.py"]
    command += ["--cli", _program(programs, "mediasift")]
    command += ["--window", _program(programs, "mediasift-window"), "--expect", expected]
    # smoke makes its own clean environment and working folder.
    subprocess.run([*command, "--work", work], check=True)


def try_without_extras(wheel: Path, work: Path) -> None:
    """Without the extras the command line works, and says what is missing."""
    programs = new_environment(work / "without extras", f"mediasift @ {wheel.as_uri()}")
    home = work / "home"
    media = work / smoke.FOLDER
    for folder in (home, media):
        folder.mkdir()
    _plant(media)
    environment = smoke.clean_environment(home)
    environment["QT_QPA_PLATFORM"] = "offscreen"  # no message box that nobody would close
    cli = _program(programs, "mediasift")

    def said(program: str, *arguments: str) -> smoke.Answer:
        return smoke.run([program, *arguments], environment, home)

    _expect_missing_parts(said(cli, "--json", "doctor").document())
    said(cli, "doctor").ended_with(0)
    found = said(cli, "--json", "scan", str(media)).document()
    smoke.expect(found["state"] == "done" and not found["errors"], f"scan: {found}")
    groups = said(cli, "--json", "dupes", "--all").document()["groups"]
    names = [sorted(Path(file["path"]).name for file in group["files"]) for group in groups]
    smoke.expect(names == [["copy.jpg", "first.jpg"]], f"dupes found {names}")
    for program, arguments in ((cli, ["gui"]), (_program(programs, "mediasift-window"), [])):
        answer = said(program, *arguments).ended_with(1)
        told = "pip install PySide6-Essentials" in answer.errors
        smoke.expect(told, f"{answer.command}: {answer.errors}")


def _expect_missing_parts(document: dict[str, object]) -> None:
    smoke.expect(document["installed"] == "package", f"installed as {document['installed']}")
    parts = document["parts"]
    assert isinstance(parts, dict)
    for name in ("heic", "raw", "window"):
        part = parts[name]
        smoke.expect(part["state"] == "missing", f"{name} is {part['state']}")
        smoke.expect("pip install" in part["advice"], f"no advice for {name}: {part}")


def _plant(media: Path) -> None:
    sys.path.insert(0, str(ROOT))
    from tests.media import images

    first = images.save_jpeg(images.scene(1), media / "first.jpg")
    shutil.copyfile(first, media / "copy.jpg")
    images.save_jpeg(images.scene(2), media / "other.jpg")


def try_wheel(wheel: Path, expected: str = EVERYTHING) -> None:
    wheel = wheel.resolve()
    with tempfile.TemporaryDirectory(prefix="mediasift wheel ") as temporary:
        work = Path(temporary).resolve()
        try_with_extras(wheel, work, expected)
        try_without_extras(wheel, work)
    print("The wheel works, with and without its extras.")


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The Python packages of MediaSift.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tools", help="write the build tools").add_argument("file", type=Path)
    building = commands.add_parser("build", help="make the wheel and the sdist")
    building.add_argument("--out", type=Path, default=ROOT / "dist" / "python")
    trying = commands.add_parser("try", help="install a wheel and use it")
    trying.add_argument("wheel", type=Path)
    trying.add_argument("--expect", default=EVERYTHING, help=f"for smoke.py: {EVERYTHING}")
    chosen = parser.parse_args(arguments)
    if chosen.command == "tools":
        chosen.file.write_text(requirements(), encoding="utf-8", newline="\n")
    elif chosen.command == "build":
        for file in build(chosen.out.resolve()):
            print(file)
    else:
        try_wheel(chosen.wheel, chosen.expect)
    return 0


if __name__ == "__main__":
    sys.exit(main())
