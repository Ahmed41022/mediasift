"""Songs whose tags need fixing, one case each: see the names below."""

from __future__ import annotations

from pathlib import Path

from tests.media.audio import encode, melody, retag, write_wav

FAIRUZ = "فيروز"
GARBLED = FAIRUZ.encode("cp1256").decode("latin-1")
"""The Arabic name as programs show it that read its bytes as Western European text."""

BROKEN, GOOD, ALSO_GOOD = "Arabic/أغنية ١.mp3", "Arabic/2.flac", "Arabic/3.m4a"
SHOUTED, USUAL, ALSO_USUAL = "Björk/shouted.mp3", "Björk/usual.flac", "Björk/also usual.ogg"
BOTH = "Both.mp3"
"""One fix of each kind in one file."""
LOSSY_TAGS = "Program data.flac"
"""Holds a block ffmpeg would drop: refused, but only once the copy is made."""
NO_FORMAT = "Plain.wav"
"""A format whose tags are not fixed: refused already in the dry run."""

ENCODING, SPELLING = "encoding", "spelling"
FIXES = {
    BROKEN: {"artist": (GARBLED, FAIRUZ, ENCODING)},
    SHOUTED: {"artist": ("BJÖRK", "Björk", SPELLING)},
    BOTH: {"artist": ("björk", "Björk", SPELLING), "title": (GARBLED, FAIRUZ, ENCODING)},
    LOSSY_TAGS: {"artist": ("BJörk", "Björk", SPELLING)},
}
"""What must be proposed: old text, new text and the reason for each tag."""

_TAGS = {
    BROKEN: {"artist": GARBLED, "title": "One"},
    GOOD: {"artist": FAIRUZ, "title": "Two"},
    ALSO_GOOD: {"artist": FAIRUZ, "title": "Three"},
    SHOUTED: {"artist": "BJÖRK", "title": "Four"},
    USUAL: {"artist": "Björk", "title": "Five"},
    ALSO_USUAL: {"artist": "Björk", "title": "Six"},
    BOTH: {"artist": "björk", "title": GARBLED},
    LOSSY_TAGS: {"artist": "BJörk", "title": "Seven"},
    NO_FORMAT: {"artist": "BjörK", "title": "Eight"},
}


def build_tagged(folder: Path, work: Path) -> Path:
    """Write the songs below ``folder``; ``work`` is a scratch folder outside it."""
    work.mkdir(parents=True, exist_ok=True)
    source = write_wav(work / "song.wav", melody(5, 1.5))
    plain = {ext: encode(source, work / f"plain{ext}") for ext in (".mp3", ".flac", ".m4a", ".ogg")}
    plain[".wav"] = source
    for rel, tags in _TAGS.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        retag(plain[path.suffix], path, tags)
    _add_program_data(folder / LOSSY_TAGS)
    return folder


def _add_program_data(flac: Path) -> None:
    """Put an APPLICATION block right after the first block."""
    data = flac.read_bytes()
    first = 8 + int.from_bytes(data[5:8], "big")
    block = b"test" + b"program data"
    flac.write_bytes(data[:first] + b"\x02" + len(block).to_bytes(3, "big") + block + data[first:])
