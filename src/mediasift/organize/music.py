"""Organizing music by its tags: the plan, and a report of tags that would trouble it.

``music_plan`` is an organize plan (``organize.plan``) for sound files only, with the same
target checks, refusals and unique names, and is carried out by the same ``actions.move``. It
differs in two ways:

* Voice notes and recordings are not music. A file without an artist, an album and a title
  stays where it is (``untagged``), unless the caller asks for those files too. A file whose
  tags were never read, or could not be, always stays (``tags_unread``): it may well be music
  whose place is not known yet.
* One album is not split because its files spell a name differently. Folders in the same
  place that differ only in case, in the spaces around the name or in Unicode form get one
  spelling, the one most files use (then the first by code point). Case is compared by
  ``name_key``, as everywhere in planning. Nothing else is ever merged on purpose, but names
  that are equal once made safe ("AC/DC" and "AC_DC") are one folder. A folder already in the
  target keeps its spelling, as always.

``tag_report`` reads stored metadata only. It also names what is *not* merged but may be the
same: Arabic names that differ only by letter forms (أ/ا, ى/ي, ة/ه), tatweel or diacritics.

``propose_tag_edits`` turns what can surely be put right into proposed tag edits: text that was
read in the wrong character set, and one spelling for a name that differs only in case, outer
spaces or Unicode form. They are proposals only: ``actions.retag`` carries out the ones the
user chose.

Nothing here changes a file or the database.
"""

from __future__ import annotations

import os
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from mediasift.core.paths import display_path, fs_path
from mediasift.core.types import FileRecord, MediaMetadata, MediaType
from mediasift.db.connection import Database
from mediasift.jobs.context import JobContext
from mediasift.organize.plan import (
    OrganizePlan,
    Refusal,
    RenderedFile,
    build_plan,
    chosen_roots,
    present_files,
    with_metadata,
)
from mediasift.organize.templates import (
    MUSIC_TEMPLATE,
    UNKNOWN_ARTIST,
    Change,
    ChangeKind,
    MusicTags,
    Template,
    name_key,
    split_name,
    tag_text,
    tag_total,
)
from mediasift.readers.audio import suggest_tag_text

STAGE_REPORT = "checking tags"
STAGE_PROPOSE = "looking for tags to fix"
UNTAGGED = "untagged"
TAGS_UNREAD = "tags_unread"

_AUDIO = frozenset({MediaType.AUDIO})


# --- the plan -------------------------------------------------------------------------


def music_plan(
    db: Database,
    target: str | os.PathLike[str],
    template: Template | str = MUSIC_TEMPLATE,
    *,
    root_ids: Iterable[int] | None = None,
    include_untagged: bool = False,
    job: JobContext | None = None,
    not_after: datetime | None = None,
) -> OrganizePlan:
    """Plan to move the present sound files of ``root_ids`` to ``target / template``.

    ``include_untagged`` also plans files without artist, album and title (they go to
    "Unknown artist/Unknown album" under their own names). Everything else, the errors
    included, is as for ``organize_plan``.
    """

    def refuse(file: FileRecord, metadata: MediaMetadata | None) -> Refusal | None:
        if metadata is None:
            message = f"the tags of {display_path(file.path)} have not been read, so it stays"
            return Refusal(file.path, TAGS_UNREAD, message, file.id)
        if include_untagged or _is_tagged(MusicTags.of(metadata)):
            return None
        message = (
            f"{display_path(file.path)} has no artist, album or title, so it may be a voice "
            "note or a recording and stays"
        )
        return Refusal(file.path, UNTAGGED, message, file.id)

    return build_plan(
        db,
        target,
        template,
        root_ids=root_ids,
        media_types=_AUDIO,
        job=job,
        not_after=not_after,
        refuse=refuse,
        arrange=_one_spelling,
    )


def _is_tagged(tags: MusicTags) -> bool:
    return any(tags.value(name) is not None for name in ("artist", "album", "title"))


def _spelling_key(name: str) -> str:
    """Equal for names that differ only in case, surrounding spaces or Unicode form."""
    return name_key(name.strip())


def _best(spellings: Counter[str]) -> str:
    """The spelling most files use; for equal numbers the first by code point."""
    return min(spellings, key=lambda name: (-spellings[name], name))


def _one_spelling(files: list[RenderedFile]) -> Iterator[RenderedFile]:
    """The same files, with one spelling for each folder of the plan."""
    keys = [tuple(map(_spelling_key, item.path.folders)) for item in files]
    seen: defaultdict[tuple[str, ...], Counter[str]] = defaultdict(Counter)
    for item, key in zip(files, keys, strict=True):
        for depth, name in enumerate(item.path.folders, 1):
            seen[key[:depth]][name] += 1
    best = {key: _best(spellings) for key, spellings in seen.items()}
    for item, key in zip(files, keys, strict=True):
        folders = tuple(best[key[:depth]] for depth in range(1, len(key) + 1))
        yield item if folders == item.path.folders else _respelled(item, folders)


def _respelled(item: RenderedFile, folders: tuple[str, ...]) -> RenderedFile:
    changes = tuple(
        Change(ChangeKind.EXISTING, f"folder {index}", before, after)
        for index, (before, after) in enumerate(zip(item.path.folders, folders, strict=True), 1)
        if before != after
    )
    path = replace(item.path, folders=folders, changes=(*item.path.changes, *changes))
    return replace(item, path=path)


# --- files that stay behind -----------------------------------------------------------

_SIDECAR_EXTENSIONS = frozenset({".lrc", ".cue", ".m3u", ".m3u8"})
_COVER_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_COVER_NAMES = frozenset({"cover", "folder", "front", "back", "album", "albumart"})


def folders_with_leftovers(plan: OrganizePlan) -> tuple[Path, ...]:
    """Folders where covers, lyrics or playlists stay behind when the songs of ``plan`` move.

    Such files are not moved with the songs. One counts as left behind when the song it is
    named after gets another place or name, or when no planned song is in its folder
    afterwards. The folders are listed on disk; one that cannot be read is left out.
    """
    moving: defaultdict[Path, set[str]] = defaultdict(set)
    for move in plan.moves:
        moving[move.file.path.parent].add(name_key(move.file.path.stem))
    used = {planned.destination.parent for planned in plan.files}
    return tuple(
        folder
        for folder, stems in sorted(moving.items())
        if any(folder not in used or stem in stems for stem in _sidecars(folder))
    )


def _sidecars(folder: Path) -> list[str]:
    """``name_key`` of the stem of each file that goes with songs in ``folder``."""
    try:
        with os.scandir(fs_path(folder)) as entries:
            names = [entry.name for entry in entries if entry.is_file(follow_symlinks=False)]
    except OSError:
        return []
    return [name_key(split_name(name)[0]) for name in names if _is_sidecar(name)]


def _is_sidecar(name: str) -> bool:
    stem, ext = split_name(name.casefold())
    return ext in _SIDECAR_EXTENSIONS or (ext in _COVER_EXTENSIONS and stem in _COVER_NAMES)


# --- the tag report -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Spelling:
    """One way a name is written in the tags, exactly, and how many files write it so."""

    text: str
    files: int


@dataclass(frozen=True, slots=True)
class SpellingGroup:
    """One name written in several ways, the most used first.

    ``field`` is ``artist``, ``album`` or ``album_artist`` (for that one, files without the
    tag count with the name the plan uses instead). ``merged``: the plan puts them all in one
    folder; otherwise they stay apart until the tags are changed. ``album_artist`` says whose
    album it is, and is empty for the other fields.
    """

    field: str
    spellings: tuple[Spelling, ...]
    merged: bool
    album_artist: str = ""


@dataclass(frozen=True, slots=True)
class TrackProblem:
    """An album, or one disc of it, whose track numbers have gaps or repeat.

    ``missing`` holds first and last number of each gap, counted from 1 to the highest number
    or the total the tags give ("3/12"). ``files`` is how many of its files have a number:
    a single song from an album has gaps too, and an interface may leave those out.
    ``disc`` is None when no file of the album has a disc number.
    """

    album_artist: str
    album: str
    disc: int | None
    files: int
    missing: tuple[tuple[int, int], ...]
    repeated: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TagReport:
    """What organizing by tags would stumble on. Deterministic for the same library.

    ``files`` is how many sound files were looked at. ``unread`` have no stored tags and
    ``untagged`` no artist, album and title (voice notes, mostly); neither is in the four
    ``without`` lists, which are about music.
    """

    files: int
    unread: tuple[FileRecord, ...]
    untagged: tuple[FileRecord, ...]
    without_title: tuple[FileRecord, ...]
    without_artist: tuple[FileRecord, ...]
    without_album: tuple[FileRecord, ...]
    without_track: tuple[FileRecord, ...]
    spellings: tuple[SpellingGroup, ...]
    tracks: tuple[TrackProblem, ...]


def tag_report(
    db: Database, *, root_ids: Iterable[int] | None = None, job: JobContext | None = None
) -> TagReport:
    """Look through the stored tags of the files ``music_plan`` would look at. Reads only."""
    job = job or JobContext()
    roots, _refused = chosen_roots(db, root_ids)
    files, _quarantined = present_files(db, roots, _AUDIO)
    collected = _Collected()
    with job.stage(STAGE_REPORT, len(files)) as stage:
        for file, metadata in with_metadata(db, files):
            job.raise_if_cancelled()
            collected.add(file, metadata)
            stage.advance(current=display_path(file.path))
    without = collected.without
    return TagReport(
        files=len(files),
        unread=tuple(collected.unread),
        untagged=tuple(collected.untagged),
        without_title=tuple(without["title"]),
        without_artist=tuple(without["artist"]),
        without_album=tuple(without["album"]),
        without_track=tuple(without["track"]),
        spellings=tuple(collected.spelling_groups()),
        tracks=tuple(collected.track_problems()),
    )


@dataclass(slots=True)
class _Name:
    """The ways one name is written: how many files use each, and what the plan makes of it."""

    spellings: Counter[str] = field(default_factory=Counter)
    folders: set[tuple[str, ...]] = field(default_factory=set)
    owners: Counter[str] = field(default_factory=Counter)


@dataclass(slots=True)
class _Album:
    artists: Counter[str] = field(default_factory=Counter)
    names: Counter[str] = field(default_factory=Counter)
    tracks: defaultdict[int | None, Counter[int]] = field(
        default_factory=lambda: defaultdict(Counter)
    )
    totals: dict[int | None, int] = field(default_factory=dict)


class _Collected:
    """The tags of all files, grouped as they are read."""

    def __init__(self) -> None:
        self.unread: list[FileRecord] = []
        self.untagged: list[FileRecord] = []
        self.without: defaultdict[str, list[FileRecord]] = defaultdict(list)
        self._artists: defaultdict[str, _Name] = defaultdict(_Name)
        self._album_artists: defaultdict[str, _Name] = defaultdict(_Name)
        self._own_album_artist: set[str] = set()
        self._album_names: defaultdict[tuple[str, str], _Name] = defaultdict(_Name)
        self._albums: defaultdict[tuple[str, str], _Album] = defaultdict(_Album)

    def add(self, file: FileRecord, metadata: MediaMetadata | None) -> None:
        if metadata is None:
            self.unread.append(file)
            return
        tags = MusicTags.of(metadata)
        if not _is_tagged(tags):
            self.untagged.append(file)
            return
        for name in ("title", "artist", "album", "track"):
            if tags.value(name) is None:
                self.without[name].append(file)
        self._add_artists(tags)
        if tag_text(tags.album) is not None:
            self._add_album(tags, tag_total(metadata.track))

    def _add_artists(self, tags: MusicTags) -> None:
        artist = tag_text(tags.artist)
        if artist is not None and tags.artist is not None:
            _count(self._artists[_loose_key(artist)], tags.artist, _spelling_key(artist))
        used = tags.value("albumartist")
        if used is None:
            return
        own = tags.album_artist if tag_text(tags.album_artist) is not None else None
        key = _loose_key(str(used))
        if own is not None:
            self._own_album_artist.add(key)
        # The name as written: the tag's own text, or the artist's that stands in for it.
        text = own if own is not None else str(used) if tags.compilation else str(tags.artist)
        _count(self._album_artists[key], text, _spelling_key(str(used)))

    def _add_album(self, tags: MusicTags, total: int | None) -> None:
        owner = str(tags.value("albumartist") or UNKNOWN_ARTIST)
        name = str(tags.value("album"))
        plan_key = (_spelling_key(owner), _spelling_key(name))
        written = self._album_names[_loose_key(owner), _loose_key(name)]
        _count(written, str(tags.album), *plan_key)
        written.owners[owner] += 1
        album = self._albums[plan_key]
        album.artists[owner] += 1
        album.names[name] += 1
        if tags.track is not None:
            album.tracks[tags.disc][tags.track] += 1
            album.totals[tags.disc] = max(album.totals.get(tags.disc, 0), total or 0)

    # --- results ---

    def spelling_groups(self) -> Iterator[SpellingGroup]:
        yield from _groups("artist", self._artists)
        for key, album in sorted(self._album_names.items()):
            yield from _groups("album", {" ".join(key): album}, _best(album.owners))
        # Without a tag of its own among them, it is a group of artists and already listed.
        own = {k: n for k, n in self._album_artists.items() if k in self._own_album_artist}
        yield from _groups("album_artist", own)

    def track_problems(self) -> Iterator[TrackProblem]:
        for _key, album in sorted(self._albums.items()):
            for disc, numbers, total in _discs(album):
                missing = tuple(_gaps(numbers, total))
                repeated = tuple(sorted(n for n, files in numbers.items() if files > 1))
                if missing or repeated:
                    yield TrackProblem(
                        album_artist=_best(album.artists),
                        album=_best(album.names),
                        disc=disc,
                        files=numbers.total(),
                        missing=missing,
                        repeated=repeated,
                    )


def _count(name: _Name, text: str, *folder: str) -> None:
    name.spellings[text] += 1
    name.folders.add(folder)


def _groups(
    field_name: str, names: dict[str, _Name], album_artist: str = ""
) -> Iterator[SpellingGroup]:
    for _key, name in sorted(names.items()):
        if len(name.spellings) < 2:
            continue
        ordered = sorted(name.spellings.items(), key=lambda item: (-item[1], item[0]))
        spellings = tuple(Spelling(text, files) for text, files in ordered)
        yield SpellingGroup(field_name, spellings, len(name.folders) == 1, album_artist)


def _discs(album: _Album) -> Iterator[tuple[int | None, Counter[int], int]]:
    """Track numbers and the total of each disc. Files without a disc number count as disc 1
    when other files of the album have one."""
    if set(album.tracks) <= {None}:
        if album.tracks:
            yield None, album.tracks[None], album.totals[None]
        return
    numbers: defaultdict[int, Counter[int]] = defaultdict(Counter)
    totals: Counter[int] = Counter()
    for disc, tracks in album.tracks.items():
        numbers[disc or 1].update(tracks)
        totals[disc or 1] = max(totals[disc or 1], album.totals[disc])
    for number in sorted(numbers):
        yield number, numbers[number], totals[number]


def _gaps(numbers: Iterable[int], total: int) -> Iterator[tuple[int, int]]:
    """First and last of each run of numbers that no file has, from 1 on."""
    expected = 1
    for number in sorted(set(numbers)):
        if number > expected:
            yield expected, number - 1
        expected = number + 1
    if total >= expected:
        yield expected, total


# --- proposed edits -------------------------------------------------------------------


class EditReason(StrEnum):
    """Why a new text is proposed for a tag."""

    ENCODING = "encoding"
    """The text was read in the wrong character set; this is what it was meant to say."""
    SPELLING = "spelling"
    """Most files write the same name this way."""


@dataclass(frozen=True, slots=True)
class TagProposal:
    """New text for some tags of one file, to be shown to the user before anything is done.

    ``changes``, ``before`` and ``reasons`` have the same keys: ``artist``, ``album``,
    ``title``, ``album_artist`` or ``genre``. A text that was repaired and then also brought
    to the common spelling has the reason ``encoding``.
    """

    file: FileRecord
    changes: Mapping[str, str]
    before: Mapping[str, str]
    reasons: Mapping[str, EditReason]


@dataclass(slots=True)
class _Texts:
    """The text tags of one file: as written, and as they will be proposed."""

    file: FileRecord
    before: dict[str, str]
    after: dict[str, str]
    owner: str = ""


def propose_tag_edits(
    db: Database, *, root_ids: Iterable[int] | None = None, job: JobContext | None = None
) -> tuple[TagProposal, ...]:
    """Edits for the findings of ``tag_report`` that have one sure answer. Reads only.

    From stored metadata, like the report. Names that only *may* be the same (Arabic letter
    forms, diacritics) are never proposed, and neither are missing tags. Whether a file's
    format can be changed at all is for ``actions.retag`` to say.
    """
    job = job or JobContext()
    roots, _refused = chosen_roots(db, root_ids)
    files, _quarantined = present_files(db, roots, _AUDIO)
    found = []
    with job.stage(STAGE_PROPOSE, len(files)) as stage:
        for file, metadata in with_metadata(db, files):
            job.raise_if_cancelled()
            if metadata is not None:
                found.append(_repaired(file, metadata))
            stage.advance(current=display_path(file.path))
    _unify(found)
    return tuple(_proposal(texts) for texts in found if texts.after != texts.before)


def _repaired(file: FileRecord, metadata: MediaMetadata) -> _Texts:
    tags = MusicTags.of(metadata)
    written = {
        "artist": tags.artist,
        "album": tags.album,
        "title": tags.title,
        "album_artist": tags.album_artist,
        "genre": tags.genre,
    }
    before = {name: text for name, text in written.items() if text and tag_text(text)}
    after = {name: tag_text(suggest_tag_text(text)) or text for name, text in before.items()}
    known = replace(tags, artist=after.get("artist"), album_artist=after.get("album_artist"))
    owner = known.value("albumartist")
    return _Texts(file, before, after, "" if owner is None else _spelling_key(str(owner)))


def _unify(found: list[_Texts]) -> None:
    """Give each name the spelling most files use. Artists and album artists are one kind of
    name; an album is the same only when it is by the same album artist."""
    spellings: defaultdict[tuple[str, ...], Counter[str]] = defaultdict(Counter)
    for texts in found:
        for name, key in _name_keys(texts):
            spellings[key][str(tag_text(texts.after[name]))] += 1
    best = {key: _best(names) for key, names in spellings.items() if len(names) > 1}
    for texts in found:
        for name, key in list(_name_keys(texts)):
            if key in best:
                texts.after[name] = best[key]


def _name_keys(texts: _Texts) -> Iterator[tuple[str, tuple[str, ...]]]:
    for name in ("artist", "album_artist"):
        if name in texts.after:
            yield name, ("artist", _spelling_key(texts.after[name]))
    if "album" in texts.after:
        yield "album", ("album", texts.owner, _spelling_key(texts.after["album"]))


def _proposal(texts: _Texts) -> TagProposal:
    changed = [name for name, text in texts.after.items() if text != texts.before[name]]
    return TagProposal(
        file=texts.file,
        changes={name: texts.after[name] for name in changed},
        before={name: texts.before[name] for name in changed},
        reasons={
            name: EditReason.SPELLING
            if suggest_tag_text(texts.before[name]) is None
            else EditReason.ENCODING
            for name in changed
        },
    )


# --- Arabic letter forms --------------------------------------------------------------


def _loose_form(char: str) -> str:
    """An Arabic presentation form (as old programs store it) as ordinary letters."""
    return unicodedata.normalize("NFKC", char).strip()


_LOOSE: dict[int, str | None] = {
    code: _loose_form(chr(code))
    for block in (range(0xFB50, 0xFE00), range(0xFE70, 0xFEFF))
    for code in block
}
# The same letter written differently, the Persian ye and kaf of some keyboards included.
_LETTERS = str.maketrans("أإآٱىیةک", "اااايي" + "هك")
# Honorifics, tatweel, vowel and other marks, and Quranic signs.
_MARKS = dict.fromkeys(
    (
        *range(0x0610, 0x061B),
        0x0640,
        *range(0x064B, 0x0660),
        0x0670,
        *range(0x06D6, 0x06DD),
        *range(0x06DF, 0x06E5),
        *range(0x06E7, 0x06E9),
        *range(0x06EA, 0x06EE),
    )
)
# Direction marks and joiners: they cannot be seen, and right-to-left text often has them.
_INVISIBLE = dict.fromkeys(
    (*range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0xFEFF)
)


def _loose_key(name: str) -> str:
    """Equal for names that may be the same: ``_spelling_key`` and one form for Arabic.

    Only ever used to report names, never to put files together.
    """
    composed = unicodedata.normalize("NFC", name.translate(_LOOSE))
    return _spelling_key(composed.translate(_MARKS | _INVISIBLE | _LETTERS))


__all__ = [
    "MUSIC_TEMPLATE",
    "TAGS_UNREAD",
    "UNTAGGED",
    "EditReason",
    "Spelling",
    "SpellingGroup",
    "TagProposal",
    "TagReport",
    "TrackProblem",
    "folders_with_leftovers",
    "music_plan",
    "propose_tag_edits",
    "tag_report",
]
