"""Made-up programs and packages for the tests of ``packaging/``."""

from __future__ import annotations

import marshal
import struct
import sys
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "packaging"
if str(SCRIPTS) not in sys.path:
    sys.path.append(str(SCRIPTS))  # last, so that "build.py" there hides nothing

DLL = b"MZ" + bytes(60)
SO = b"\x7fELF" + bytes(60)


def program(modules: dict[str, bytes], scripts: dict[str, bytes], start: bytes = DLL) -> bytes:
    """A program as PyInstaller makes it: something that runs, and an archive behind it."""
    body, toc = b"", b""
    for name, data in scripts.items():
        packed = zlib.compress(data)
        toc += _entry(name, len(body), len(packed), len(data), 1, b"s")
        body += packed
    pyz = _modules(modules)
    toc += _entry("PYZ.pyz", len(body), len(pyz), len(pyz), 0, b"z")
    toc += _entry("X utf8=1", len(body), 0, 0, 0, b"o")
    body += pyz
    length = len(body) + len(toc) + 88
    cookie = struct.pack(
        *("!8sIIII64s", b"MEI\014\013\012\013\016", length, len(body), len(toc), 313, b"python")
    )
    return start + body + toc + cookie


def _entry(name: str, at: int, packed: int, size: int, compressed: int, kind: bytes) -> bytes:
    raw = name.encode() + b"\0"
    raw += bytes(-(18 + len(raw)) % 16)
    return struct.pack("!IIIIBc", 18 + len(raw), at, packed, size, compressed, kind) + raw


def _modules(modules: dict[str, bytes]) -> bytes:
    body, toc = bytes(17), []
    for name, data in modules.items():
        packed = zlib.compress(data)
        toc.append((name, (0, len(body), len(packed))))
        body += packed
    head = b"PYZ\0" + b"\xf3\r\r\n" + struct.pack("!i", len(body))
    return head + body[len(head) :] + marshal.dumps(toc)


def make_bundle(
    folder: Path,
    files: dict[str, bytes],
    *,
    packages: tuple[str, ...] = (),
    windows: bool = True,
) -> Path:
    """A package with two programs, these files below ``_internal`` and Python packages."""
    modules = {"mediasift": b"ours", "json": b"a part of Python"}
    modules |= {f"{name}.inner": b"theirs" for name in packages}
    suffix, start = (".exe", DLL) if windows else ("", SO)
    internal = folder / "_internal"
    internal.mkdir(parents=True)
    for name, script in (("mediasift", "cli"), ("mediasift-window", "window")):
        data = program(modules, {script: b"start"}, start)
        (folder / f"{name}{suffix}").write_bytes(data)
    with zipfile.ZipFile(internal / "base_library.zip", "w") as library:
        library.writestr("encodings/utf_8.pyc", b"")
        library.writestr("os.pyc", b"")
    for name, data in files.items():
        (internal / name).parent.mkdir(parents=True, exist_ok=True)
        (internal / name).write_bytes(data)
    return folder
