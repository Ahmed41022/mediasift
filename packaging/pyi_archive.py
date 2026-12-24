"""Read the Python code that PyInstaller packs into a program, without PyInstaller.

The licence notice has to know which Python packages are in a bundle, and the release check
which paths of the build machine are. Both look into the same archive: a table of contents at the
end of the program (the "PKG"), and in it one entry ("PYZ") with the compressed modules. The
release job has neither PyInstaller nor the Python the bundle was built with, so the modules are
only unpacked here, never loaded.
"""

from __future__ import annotations

import marshal
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass

COOKIE_MAGIC = b"MEI\014\013\012\013\016"
_COOKIE = struct.Struct("!8sIIII64s")
_ENTRY = struct.Struct("!IIIIBc")
_PYZ_MAGIC = b"PYZ\0"
# Kinds of entry that are not a file of their own: links to files beside the program, and options.
_NO_DATA = frozenset({b"d", b"o"})
_SCRIPT = b"s"
_PYZ = b"z"


class ArchiveError(ValueError):
    """The program carries no archive, or one that cannot be read."""


@dataclass(frozen=True)
class Entry:
    """A module or script in the archive of a program."""

    name: str
    data: bytes
    is_script: bool = False


def has_archive(program: bytes) -> bool:
    """Whether this is a program PyInstaller made (and not, say, a library)."""
    return program.rfind(COOKIE_MAGIC) >= 0


def read_archive(program: bytes) -> Iterator[Entry]:
    """Every script and module in the program, unpacked."""
    start = program.rfind(COOKIE_MAGIC)
    if start < 0:
        raise ArchiveError("no PyInstaller archive in this file")
    try:
        yield from _read_package(program, start)
    except (struct.error, zlib.error, ValueError, EOFError, TypeError) as error:
        raise ArchiveError(f"the PyInstaller archive cannot be read: {error}") from error


def _read_package(program: bytes, cookie: int) -> Iterator[Entry]:
    _, length, toc_at, toc_length, _, _ = _COOKIE.unpack_from(program, cookie)
    base = cookie + _COOKIE.size - length
    position, end = base + toc_at, base + toc_at + toc_length
    if base < 0 or end > len(program):
        raise ArchiveError("the PyInstaller archive is cut off")
    while position < end:
        size, at, packed, _, compressed, kind = _ENTRY.unpack_from(program, position)
        if size <= _ENTRY.size:
            raise ArchiveError("the PyInstaller archive has a broken table of contents")
        name = program[position + _ENTRY.size : position + size].rstrip(b"\0").decode("utf-8")
        position += size
        if kind in _NO_DATA:
            continue
        data = program[base + at : base + at + packed]
        if compressed:
            data = zlib.decompress(data)
        if kind == _PYZ:
            yield from _read_modules(data)
        else:
            yield Entry(name, data, is_script=kind == _SCRIPT)


def _read_modules(pyz: bytes) -> Iterator[Entry]:
    if pyz[:4] != _PYZ_MAGIC:
        raise ArchiveError("the module archive has an unknown format")
    (toc_at,) = struct.unpack_from("!i", pyz, 8)
    # Only names and numbers are in the table, which every Python writes the same way.
    toc = marshal.loads(pyz[toc_at:])
    for name, (_, at, length) in dict(toc).items():
        yield Entry(name, zlib.decompress(pyz[at : at + length]) if length else b"")
