"""Phone pairs: two files that are one moment, found by their names in one folder.

Phones save some moments as two files. Removing one half silently breaks the other, so the
planner keeps them together and suggestions never set one against the other.

**Live Photo** (``live_photo``): a still and a short QuickTime movie with the same name in the
same folder of the same root. The still is the ``primary``, the movie the ``motion`` part::

    DCIM/IMG_0001.HEIC  +  DCIM/IMG_0001.MOV     a pair
    DCIM/IMG_0001.jpg   +  DCIM/img_0001.mov     a pair (names compare by NFC + casefold)
    A/IMG_0001.HEIC     +  B/IMG_0001.MOV        not a pair: other folder
    DCIM/IMG_0002.JPG   +  DCIM/IMG_0002.MOV     not a pair when the movie is known to be
                                                 longer than 6 s, or when both carry Apple
                                                 content identifiers that differ

Metadata that has not been read never prevents a pair: the names decide, and what is known
can only rule one out. Still extensions are ``.heic``, ``.heif``, ``.jpg`` and ``.jpeg``; the
movie is a ``.mov``.

**Edited copy** (``edited``): the edited file is ``edited``, the other ``original``. Both are
in one folder and of one media type (an edited photo is a photo); the extensions may differ::

    IMG_1234.HEIC        +  IMG_E1234.JPG        Apple: "E" after "IMG_"
    IMG_1234.MOV         +  IMG_E1234.MOV        Apple: a slow-motion video, exported
    beach.jpg            +  beach-edited.jpg     Google Photos

Only present files of enabled roots take part. Nothing here reads a file: names come from the
index and lengths and identifiers from stored metadata, which is valid only while a file keeps
its size and modified time. Results are sorted, so they are the same for the same index.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from mediasift.core import paths
from mediasift.core.types import FileRecord, FileStatus, MediaMetadata, MediaType
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.db.roots import RootsRepo

STILL_EXTENSIONS = frozenset({".heic", ".heif", ".jpg", ".jpeg"})
MOTION_EXTENSION = ".mov"

LIVE_PHOTO_MAX_MS = 6_000
"""The longest motion part. Apple's are about 3 s; a longer movie is an ordinary video."""

# Apple numbers its files IMG_1234 and calls an edited export IMG_E1234 (any extension).
_APPLE_EDITED = re.compile(r"img_e(\d+)")
_APPLE_ORIGINAL = re.compile(r"img_(\d+)")
_GOOGLE_EDITED = "-edited"


class PairKind(StrEnum):
    """What holds two files together."""

    LIVE_PHOTO = "live_photo"
    EDITED = "edited"


class Role(StrEnum):
    """A file's part in its pair."""

    PRIMARY = "primary"
    MOTION = "motion"
    ORIGINAL = "original"
    EDITED = "edited"


@dataclass(frozen=True, slots=True, order=True)
class Pair:
    """Two files of one moment: ``first`` is the still or the original, ``second`` the motion
    part or the edited copy."""

    kind: PairKind
    first: int
    second: int

    @property
    def roles(self) -> tuple[Role, Role]:
        """The roles of ``first`` and ``second``."""
        if self.kind is PairKind.LIVE_PHOTO:
            return Role.PRIMARY, Role.MOTION
        return Role.ORIGINAL, Role.EDITED


@dataclass(frozen=True, slots=True, order=True)
class Companion:
    """The other file of a pair, seen from one file. ``role`` is the other file's role."""

    file_id: int
    kind: PairKind
    role: Role


def companions(db: Database, file_ids: Iterable[int]) -> dict[int, tuple[Companion, ...]]:
    """The companions of each of these files; files without one are left out.

    A file may have several: a Live Photo whose still is also an edited copy, or a still
    saved both as HEIC and as JPEG beside one movie.
    """
    wanted = set(file_ids)
    found: dict[int, list[Companion]] = defaultdict(list)
    for pair in pairs_near(db, wanted):
        first_role, second_role = pair.roles
        if pair.first in wanted:
            found[pair.first].append(Companion(pair.second, pair.kind, second_role))
        if pair.second in wanted:
            found[pair.second].append(Companion(pair.first, pair.kind, first_role))
    return {file_id: tuple(sorted(found[file_id])) for file_id in sorted(found)}


def pairs_near(db: Database, file_ids: Iterable[int]) -> list[Pair]:
    """Every pair with one of these files in it, and any other pair of the names in those.

    One query per folder, which lists the names in it from the index; more is read only of the
    files whose names may make a pair. Nothing is read from disk.
    """
    files = FilesRepo(db)
    enabled = {root.id for root in RootsRepo(db).list(enabled_only=True)}
    folders: dict[tuple[int, bytes], set[str]] = defaultdict(set)
    for record in files.get_many(file_ids).values():
        if _usable(record, enabled):
            stem, _ = _split(record.rel_path.name)
            place = record.root_id, paths.path_to_bytes(record.rel_path.parent)
            folders[place].update(_related_stems(stem))
    found: set[Pair] = set()
    for (root_id, folder), stems in sorted(folders.items()):
        named: dict[str, list[int]] = defaultdict(list)
        for file_id, name in files.names_in_folder(root_id, paths.bytes_to_path(folder)):
            stem, _ = _split(name)
            if stem in stems:
                named[stem].append(file_id)
        if sum(map(len, named.values())) < 2:
            continue
        related = files.get_many(sorted(i for ids in named.values() for i in ids))
        usable = [r for r in related.values() if _usable(r, enabled)]
        found.update(find_pairs(usable, _live_metadata(db, usable)))
    return sorted(found)


def find_pairs(
    records: Sequence[FileRecord], metadata: Mapping[int, MediaMetadata] | None = None
) -> list[Pair]:
    """Pairs among these files, by name alone, ruled out by ``metadata`` where it is known.

    Pure: the caller chooses the files (present ones of enabled roots). Files of different
    folders or roots never pair.
    """
    known = metadata or {}
    folders: dict[tuple[int, bytes], list[FileRecord]] = defaultdict(list)
    for record in records:
        folders[(record.root_id, paths.path_to_bytes(record.rel_path.parent))].append(record)
    found: set[Pair] = set()
    for members in folders.values():
        found.update(_in_folder(members, known))
    return sorted(found)


def name_key(name: str) -> str:
    """How names are compared: NFC, then casefold (as file names are elsewhere)."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


# --- one folder ---------------------------------------------------------------------


def _usable(record: FileRecord, enabled: set[int]) -> bool:
    return record.status is FileStatus.PRESENT and record.root_id in enabled


def _split(name: str) -> tuple[str, str]:
    """Stem and extension of a file's name, compared by :func:`name_key`."""
    name = name_key(name)
    dot = name.rfind(".")
    return (name[:dot], name[dot:]) if dot > 0 else (name, "")


def _in_folder(members: list[FileRecord], metadata: Mapping[int, MediaMetadata]) -> set[Pair]:
    by_stem: dict[str, list[FileRecord]] = defaultdict(list)
    for record in members:
        by_stem[_split(record.rel_path.name)[0]].append(record)
    found: set[Pair] = set()
    for stem, named in by_stem.items():
        found.update(_live_photos(named, metadata))
        original = _original_stem(stem)
        if original is not None:
            found.update(_edited(by_stem.get(original, []), named))
    return found


def _live_photos(named: list[FileRecord], metadata: Mapping[int, MediaMetadata]) -> set[Pair]:
    """Live Photos among files with one stem."""
    stills = [r for r in named if _is_still(r)]
    motions = [r for r in named if _is_motion(r)]
    return {
        Pair(PairKind.LIVE_PHOTO, still.id, motion.id)
        for still in stills
        for motion in motions
        if _live_metadata_agrees(metadata.get(still.id), metadata.get(motion.id))
    }


def _is_still(record: FileRecord) -> bool:
    return (
        record.media_type is MediaType.IMAGE and _split(record.rel_path.name)[1] in STILL_EXTENSIONS
    )


def _is_motion(record: FileRecord) -> bool:
    return (
        record.media_type is MediaType.VIDEO and _split(record.rel_path.name)[1] == MOTION_EXTENSION
    )


def _live_metadata_agrees(still: MediaMetadata | None, motion: MediaMetadata | None) -> bool:
    """False only when what is known rules the pair out."""
    length = None if motion is None else motion.duration_ms
    if length is not None and length > LIVE_PHOTO_MAX_MS:
        return False
    first = _identifier(still)
    second = _identifier(motion)
    return first is None or second is None or first == second


def _identifier(metadata: MediaMetadata | None) -> str | None:
    """Apple's content identifier, which the still and the movie of a Live Photo share."""
    if metadata is None:
        return None
    value = metadata.extra.get("content_identifier")
    return value if isinstance(value, str) and value else None


def _related_stems(stem: str) -> set[str]:
    """The stems that a file with this one can make a pair with, its own included."""
    related = {stem, stem + _GOOGLE_EDITED}
    if (original := _original_stem(stem)) is not None:
        related.add(original)
    if (apple := _APPLE_ORIGINAL.fullmatch(stem)) is not None:
        related.add(f"img_e{apple.group(1)}")
    return related


def _original_stem(stem: str) -> str | None:
    """The stem of the original that an edited copy's stem names, or None."""
    apple = _APPLE_EDITED.fullmatch(stem)
    if apple is not None:
        return f"img_{apple.group(1)}"
    if stem.endswith(_GOOGLE_EDITED) and len(stem) > len(_GOOGLE_EDITED):
        return stem.removesuffix(_GOOGLE_EDITED)
    return None


def _edited(originals: list[FileRecord], edited: list[FileRecord]) -> set[Pair]:
    return {
        Pair(PairKind.EDITED, original.id, copy.id)
        for original in originals
        for copy in edited
        if original.media_type is copy.media_type and original.id != copy.id
    }


def _live_metadata(db: Database, records: list[FileRecord]) -> dict[int, MediaMetadata]:
    """Stored metadata of the files that could be half of a Live Photo, and only those.

    A folder of thousands of photos and no movies needs no metadata at all.
    """
    stills: dict[str, list[int]] = defaultdict(list)
    motions: dict[str, list[int]] = defaultdict(list)
    for record in records:
        if _is_still(record):
            stills[_split(record.rel_path.name)[0]].append(record.id)
        elif _is_motion(record):
            motions[_split(record.rel_path.name)[0]].append(record.id)
    ids = [i for stem in stills.keys() & motions.keys() for i in stills[stem] + motions[stem]]
    return MetadataRepo(db).get_many(ids) if ids else {}
