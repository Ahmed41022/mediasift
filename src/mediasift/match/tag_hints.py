"""Tag hints: sound files whose tags name the same artist and title.

A :attr:`MatchKind.AUDIO_TAGS` group is a **hint, never proof**. Tags say what somebody
called a file, not what it sounds like: the members may be another version, a live
recording, a remaster, or a file whose sound could not be compared. So the confidence is at
most 0.3, a group frees no bytes, and nothing in it may ever be suggested for removal
(whoever turns groups into decisions must leave these to the user).

Only stored metadata is read; no sound is decoded here. Both tags are needed, placeholders
("Unknown artist", "Track 01") never match, and version words such as "live" or "remix"
stay part of the title, so a live version does not join the studio one. A remaster note on
its own is not a version: it is left out of the comparison. Groups that add nothing to a
stored exact, similar-audio or voice-note group are not stored.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache

from mediasift.core.types import MatchGroup, MatchKind, MatchMember, MediaMetadata, MediaType
from mediasift.db._util import chunked
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.db.metadata import MetadataRepo
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

STAGE_TAG_HINTS = "comparing tags"

MAX_GROUP = 50
MAX_TAG = 500
"""Longer artist and title tags are damage or a text pasted in, and slow to normalise."""
CONFIDENCE = 0.3
CONFIDENCE_OTHER_LENGTH = 0.15
# "Very different lengths": more than both of these apart.
LENGTH_RATIO = 0.15
LENGTH_SECONDS = 10.0

# A group of these kinds that already holds all the files says everything a hint would.
_STRONGER = (MatchKind.EXACT, MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE)

_PAGE = 1000

EnsureMetadata = Callable[[JobContext], object]
"""Reads and stores the metadata of the files that lack it (the organizer's job)."""


# --------------------------------------------------------------------------- normalising

_LETTERS = str.maketrans(
    {"ى": "ي", "ة": "ه", "ٱ": "ا", "ـ": None}
    | {chr(0x0660 + n): str(n) for n in range(10)}
    | {chr(0x06F0 + n): str(n) for n in range(10)}
    # Apostrophes join a word instead of splitting it: "Don't" is "Dont".
    | dict.fromkeys("'`´‘’ʼ")
)

_FEAT_WORDS = r"(?:featuring|بمشاركه|بالاشتراك مع)\b"
_BRACKET_FEAT = re.compile(rf"[(\[{{]\s*(?:{_FEAT_WORDS}|(?:feat|ft)\b\.?)([^)\]}}]*)[)\]}}]")
# Outside brackets the guest list ends where a bracket or a " - " part begins.
_UNTIL = r"(.*?)(?=\s*[(\[{]|\s+[-–—|]\s|$)"
# In a title "ft" and "feat" need their dot ("10 ft tall"); artist names are often without.
_TITLE_FEAT = re.compile(rf"(?<=\S)\s+(?:{_FEAT_WORDS}|(?:feat|ft)\.){_UNTIL}")
_ARTIST_FEAT = re.compile(rf"(?<=\S)\s+(?:{_FEAT_WORDS}|(?:feat|ft)\b\.?){_UNTIL}")

_VERSION_WORDS = re.compile(
    r"\b(?:live|remix|mix|edit|version|instrumental|acoustic|unplugged|karaoke|demo"
    r"|لايف|حفله|حفل|مباشر|ريمكس|موسيقي|عزف|اكوستيك|كاريوكي)\b"
)

_REMASTER = r"(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?re-?master(?:ed)?(?:\s+version)?(?:\s+\d{4})?"
_REMASTER_NOTE = re.compile(rf"[(\[{{]\s*{_REMASTER}\s*[)\]}}]|\s+[-–—]\s+{_REMASTER}\s*$")

# "01 - x", "3. x", "07 x". A bare "7 Years" or "99 Luftballons" keeps its number.
_TRACK_NUMBER = re.compile(r"^\s*(?:\d{1,3}\s*[.)_\-–—]\s+|0\d{0,2}[\s._)\-–—]+)(?=\S)")


def _fold(text: str) -> str:
    """One spelling of the letters: NFKC, casefold, unified Arabic forms, no diacritics.

    Decomposing first turns أ إ آ into a bare alef and a mark, which goes with the other
    marks. Accents of other scripts stay.
    """
    if text.isascii():  # most tags: nothing to decompose or unify
        return text.casefold().translate(_LETTERS)
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text).casefold())
    kept = "".join(c for c in decomposed if not _ignored(c))
    return unicodedata.normalize("NFC", kept).translate(_LETTERS)


def _ignored(char: str) -> bool:
    """Arabic diacritics, and invisible characters such as direction marks."""
    category = unicodedata.category(char)
    return category == "Cf" or (category == "Mn" and "\u0600" <= char <= "\u08ff")


def _collapse(text: str) -> str:
    """Punctuation and runs of blanks become one space. "C#" and "A+" keep their sign."""
    out: list[str] = []
    for char in text:
        sign = char in "#+" and out and out[-1] != " "
        if sign or unicodedata.category(char)[0] in "LMN":
            out.append(char)
        else:
            out.append(" ")
    return " ".join("".join(out).split())


def _without_guests(match: re.Match[str]) -> str:
    """Drop a "feat." part, but not a version word inside it."""
    return " " + " ".join(_VERSION_WORDS.findall(match.group(1)))


def _artist_once(text: str) -> str:
    folded = _fold(text)
    folded = _BRACKET_FEAT.sub(_without_guests, folded)
    return _collapse(_ARTIST_FEAT.sub(_without_guests, folded))


def _title_once(text: str) -> str:
    folded = _fold(text)
    folded = _BRACKET_FEAT.sub(_without_guests, folded)
    folded = _TITLE_FEAT.sub(_without_guests, folded)
    folded = _REMASTER_NOTE.sub(" ", folded)
    return _collapse(_TRACK_NUMBER.sub("", folded))


def _settled(once: Callable[[str], str], text: str) -> str:
    """Apply ``once`` until nothing changes, so that a key is its own key."""
    while (after := once(text)) != text:
        text = after
    return text


@lru_cache(maxsize=8192)
def normalise_artist(text: str) -> str:
    """The form in which two artist tags are compared. May be empty."""
    return _settled(_artist_once, text)


def normalise_title(text: str) -> str:
    """The form in which two title tags are compared. May be empty."""
    return _settled(_title_once, text)


# --------------------------------------------------------------------------- placeholders


def _forms(*texts: str) -> frozenset[str]:
    return frozenset(_collapse(_fold(text)) for text in texts)


_NO_ARTIST = _forms(
    "unknown", "unknown artist", "artist", "no artist", "none", "n/a", "various",
    "various artists", "va", "v.a.", "فنان", "فنان غير معروف", "غير معروف", "مجهول",
    "منوعات", "فنانون متنوعون", "مختلف الفنانين",
)  # fmt: skip

# These are placeholders with or without a number after them ("Track 01", "مسار ٣").
_NUMBERED = _forms(
    "track", "audio track", "audiotrack", "audio", "title", "untitled", "no title",
    "unknown", "unknown title", "unknown track", "unknown song", "recording",
    "new recording", "voice", "voice note", "مقطع", "المقطع", "مقطع صوتي", "تسجيل",
    "تسجيل صوتي", "تسجيل جديد", "مسار", "المسار", "صوت", "بدون عنوان", "بدون اسم",
    "غير معروف", "عنوان غير معروف",
)  # fmt: skip

# Zero-padded bare numbers, phone recorder and messenger names, and "أغنية 3". ("Song 2"
# is a real title, so English "song" is not here.)
_NO_TITLE = re.compile(
    rf"(?:(?:{'|'.join(map(re.escape, sorted(_NUMBERED)))})(?: ?\d+)*"
    r"|0\d*|(?:aud|ptt) \d{8} wa ?\d+|اغنيه ?\d+)"
)


def tag_key(meta: MediaMetadata) -> tuple[str, str] | None:
    """(artist, title) as compared, or None when a tag is missing, made up or far too long."""
    if max(len(meta.artist or ""), len(meta.title or "")) > MAX_TAG:
        return None
    artist = normalise_artist(meta.artist or "")
    title = normalise_title(meta.title or "")
    if not artist or not title or artist in _NO_ARTIST or _NO_TITLE.fullmatch(title):
        return None
    return artist, title


# --------------------------------------------------------------------------- matching


@dataclass(frozen=True, slots=True)
class Tagged:
    """A file with usable tags, as written."""

    file_id: int
    artist: str
    title: str
    duration: float | None
    """Seconds."""


@dataclass(frozen=True, slots=True)
class TagHintResult:
    """Counts of a finished run. The groups themselves are in the library."""

    run: MatchRun
    groups: int
    files: int
    """Files in the stored groups."""
    tagged: int
    """Files with a usable artist and title."""


class TagHintMatcher:
    """Groups the present sound files of enabled roots by their artist and title tags."""

    name = "audio_tags"
    version = 1

    def __init__(self, db: Database, *, ensure_metadata: EnsureMetadata | None = None) -> None:
        """``ensure_metadata`` is called first, to read files that have none stored.

        It is passed in because the code that does it is above this layer. Without it,
        only files whose metadata is already stored are compared.
        """
        self._db = db
        self._ensure = ensure_metadata

    def run(self, job: JobContext) -> TagHintResult:
        """Replace the stored tag groups. A cancelled run leaves the previous ones."""
        if self._ensure is not None:
            self._ensure(job)
        with job.stage(STAGE_TAG_HINTS) as stage:
            by_key: dict[tuple[str, str], list[Tagged]] = {}
            tagged = 0
            for page in chunked(self._sound_ids(), _PAGE):
                job.raise_if_cancelled()
                for key, entry in self._tagged(page):
                    by_key.setdefault(key, []).append(entry)
                    tagged += 1
                stage.advance(len(page))
            found = self._worth_showing(by_key)
            job.raise_if_cancelled()
            stored = MatchesRepo(self._db).replace_run(
                MatchKind.AUDIO_TAGS,
                _checked((_match_group(entries) for entries in found), job),
                matcher=self.name,
                matcher_version=self.version,
            )
        log.info("tag hints: %d groups among %d tagged files", len(found), tagged)
        return TagHintResult(stored, len(found), sum(map(len, found)), tagged)

    def _sound_ids(self) -> Iterator[int]:
        for record in FilesRepo(self._db).iter_present(media_types=(MediaType.AUDIO,)):
            yield record.id

    def _tagged(self, file_ids: Sequence[int]) -> Iterator[tuple[tuple[str, str], Tagged]]:
        metadata = MetadataRepo(self._db).get_many(file_ids)
        for file_id in file_ids:
            meta = metadata.get(file_id)
            if meta is None or (key := tag_key(meta)) is None:
                continue
            duration = None if meta.duration_ms is None else meta.duration_ms / 1000
            yield key, Tagged(file_id, meta.artist or "", meta.title or "", duration)

    def _worth_showing(self, by_key: dict[tuple[str, str], list[Tagged]]) -> list[list[Tagged]]:
        """Sets of two or more, not too many, that no stronger group already holds."""
        candidates = []
        for (artist, title), entries in by_key.items():
            if len(entries) > MAX_GROUP:
                log.warning(
                    "tag hints: %d files are tagged %r - %r; left out as a tag gone wrong",
                    len(entries),
                    artist,
                    title,
                )
            elif len(entries) > 1:
                candidates.append(entries)
        held = self._stronger_groups({e.file_id for entries in candidates for e in entries})
        return [
            entries
            for entries in candidates
            if not set.intersection(*(held.get(e.file_id, set()) for e in entries))
        ]

    def _stronger_groups(self, wanted: set[int]) -> dict[int, set[int]]:
        """For each wanted file, the stored groups of a stronger kind that hold it."""
        held: dict[int, set[int]] = {}
        if not wanted:
            return held
        matches = MatchesRepo(self._db)
        for kind in _STRONGER:
            for group in matches.iter_groups(kind):
                for member in group.members:
                    if member.file_id in wanted:
                        held.setdefault(member.file_id, set()).add(group.id)
        return held


def _very_different(durations: Sequence[float]) -> bool:
    if not durations:
        return False
    longest, apart = max(durations), max(durations) - min(durations)
    return apart > LENGTH_SECONDS and apart > LENGTH_RATIO * longest


def _match_group(entries: Sequence[Tagged]) -> MatchGroup:
    """The longest file is the centre; ``distance`` is how many seconds shorter a file is.

    ``reclaimable_bytes`` stays 0: a hint frees nothing.
    """
    centre = max(entries, key=lambda e: (e.duration or 0.0, -e.file_id))
    different = _very_different([e.duration for e in entries if e.duration is not None])
    members = []
    for entry in sorted(entries, key=lambda e: (e is not centre, e.file_id)):
        evidence: dict[str, object] = {
            "artist": entry.artist,
            "title": entry.title,
            "duration": None if entry.duration is None else round(entry.duration, 1),
        }
        if entry is centre:
            evidence["centre"] = True
        if different:
            evidence["different_length"] = True
        distance = 0.0
        if centre.duration is not None and entry.duration is not None:
            distance = round(centre.duration - entry.duration, 3)
        members.append(MatchMember(entry.file_id, distance, evidence))
    return MatchGroup(
        kind=MatchKind.AUDIO_TAGS,
        members=tuple(members),
        confidence=CONFIDENCE_OTHER_LENGTH if different else CONFIDENCE,
    )


def _checked(groups: Iterable[MatchGroup], job: JobContext) -> Iterator[MatchGroup]:
    for group in groups:
        job.raise_if_cancelled()
        yield group
    job.raise_if_cancelled()
