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
OLD_TAG = "Old tag.mp3"
"""Its tag is written in a way that is not changed: refused, but only when it is tried."""
NO_FORMAT = "Plain.wav"
"""A format whose tags are not fixed: refused already in the dry run."""

ENCODING, SPELLING = "encoding", "spelling"
FIXES = {
    BROKEN: {"artist": (GARBLED, FAIRUZ, ENCODING)},
    SHOUTED: {"artist": ("BJÖRK", "Björk", SPELLING)},
    BOTH: {"artist": ("björk", "Björk", SPELLING), "title": (GARBLED, FAIRUZ, ENCODING)},
    OLD_TAG: {"artist": ("BJörk", "Björk", SPELLING)},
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
    OLD_TAG: {"artist": "BJörk", "title": "Seven"},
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
    _mark_unsynchronised(folder / OLD_TAG)
    return folder


def _mark_unsynchronised(mp3: Path) -> None:
    """Say in its header that the ID3 tag is written the old "unsynchronised" way."""
    data = bytearray(mp3.read_bytes())
    assert data[:3] == b"ID3" and data[5] == 0
    data[5] = 0x80
    mp3.write_bytes(data)
