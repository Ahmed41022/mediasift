"""Near-exact copies of voice notes: forwarded, saved again, or converted to another format.

**What a voice note is** (:func:`looks_like_voice_note`): at most ``MAX_SECONDS`` long, and
one of

* a speech format: ``.amr``, ``.awb``, ``.3ga``;
* a name only voice notes and recorder apps give (``PTT-20240102-WA0001``, ``Voice 003``,
  ``Recording 12``, ``New Recording 5``, ``Voice memo``), in any format;
* a name messengers give to any sound they pass on (``AUD-20240102-WA0001``,
  ``audio_2024-01-02``, ``signal-2024-01-02``), when the format is one they record in
  (``.opus``, ``.ogg``, ``.oga``, ``.m4a``, ``.aac``) or the file is known to be mono. Known to
  be stereo, it is music someone sent.

``.opus`` alone does not make a voice note, nor does mono: both are used for music, and one
melody in five formats must stay one group of the audio matcher. A voice note that was given a
name of its own is therefore compared by that matcher, or found here through a copy that kept
its name.

**What is a copy** (:func:`near_exact`): two notes of one person share a voice, a rhythm and
often half their words, and the notes are short. So a pair must pass everything the audio
matcher asks (``match/sounds.py``) and more: line up within ``MAX_OFFSET`` of the start, leave
no more than ``MAX_EXTRA`` seconds of either's sound outside, differ in at most ``MAX_BER`` of
the bits, and **no half second** may differ in more than ``MAX_WORST``. Measured on generated
speech and on two voices of a speech synthesiser: copies in every format at most 0.16 and 0.26;
the same sentence with two other words as low as 0.04, but with a half second of 0.40 or
more. A sentence said twice by a person differs everywhere (0.41 and more). What this cannot
see is another syllable of a quarter second in a recording that is otherwise the same bit for
bit, which only an editor or a speech synthesiser makes.

Notes with less than two seconds of sound are left to exact matching: a "yes" is a handful of
independent bits, too few to tell it from another one.

**One group per file.** The audio matcher leaves out every file that belongs here
(:func:`voice_sounds`): the voice notes, and whatever is a near-exact copy of one under
another name. Both matchers work that out from the same pairs, so it does not matter which
runs first, or whether both do. Voice notes that are alike without being near-exact copies
(one is trimmed) are then in no group, on purpose.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import PurePath

from mediasift.core.types import MatchKind, MediaType
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.hashing.audio_fp import (
    HOP_SECONDS,
    AudioFingerprintSummary,
    ensure_audio_fingerprints,
)
from mediasift.jobs.context import JobContext
from mediasift.match.sounds import (
    Agreement,
    Grouping,
    SoundFinder,
    SoundPairs,
    checked,
    confirm,
    sound_groups,
)

log = logging.getLogger(__name__)

STAGE_GROUPS = "grouping voice notes"

MAX_SECONDS = 600.0
"""Longer recordings are lectures and meetings; their copies are the audio matcher's."""
MAX_OFFSET = 0.5
"""Seconds one copy may start later: encoders add up to a tenth."""
MAX_EXTRA = 0.5
"""Seconds of sound either may have outside the stretch they share. The last frame (0.37 s) of
a note counts as sound only when something, even silence, follows it."""
MAX_BER = 0.18
MAX_WORST = 0.33
"""Highest bit error rate over the whole note, and of any half second of it."""

_SPEECH_FORMATS = frozenset({".amr", ".awb", ".3ga"})
_MESSENGER_FORMATS = frozenset({".opus", ".ogg", ".oga", ".m4a", ".aac"})
_COPY_OF = r"(?:copy of )?"
_VOICE_NAME = re.compile(
    _COPY_OF + r"(?:ptt-\d|whatsapp ptt|voice[ _-]?(?:note|memo|message|record)"
    r"|(?:voice|rec|(?:new |call )?recording|memo|تسجيل|صوت)[ _(-]*\d"
    r"|(?:new )?recording$)",
    re.IGNORECASE,
)
_MESSENGER_NAME = re.compile(
    _COPY_OF + r"(?:aud-\d{8}-wa\d|whatsapp audio|audio[ _-]\d{4}-\d\d-\d\d|audio_\d+@\d"
    r"|signal-\d{4}-\d\d-\d\d)",
    re.IGNORECASE,
)


def looks_like_voice_note(path: PurePath, seconds: float, channels: int | None = None) -> bool:
    """True when a sound file is taken for a voice note; see the module docstring.

    ``channels`` is what the file's metadata says, None when it is not known.
    """
    if seconds > MAX_SECONDS:
        return False
    suffix = path.suffix.lower()
    if suffix in _SPEECH_FORMATS or _VOICE_NAME.match(path.stem):
        return True
    if not _MESSENGER_NAME.match(path.stem):
        return False
    return channels == 1 or (channels is None and suffix in _MESSENGER_FORMATS)


def near_exact(found: Agreement) -> bool:
    """True when a pair is one voice note in two files; see the module docstring."""
    match = found.match
    return (
        confirm(found)
        and abs(match.offset) <= MAX_OFFSET + HOP_SECONDS / 2
        and found.extra <= MAX_EXTRA
        and match.ber <= MAX_BER
        and found.worst <= MAX_WORST
    )


@dataclass(frozen=True, slots=True)
class VoiceSounds:
    """The rows of :class:`sounds.SoundPairs` that belong to voice notes, and their copies.

    ``rows``: voice notes, and sounds that are a near-exact copy of one. ``pairs``: the
    near-exact pairs among them.
    """

    rows: frozenset[int]
    pairs: Mapping[tuple[int, int], Agreement]


def voice_sounds(
    db: Database, found: SoundPairs, channels: Mapping[int, int] | None = None
) -> VoiceSounds:
    """What the voice-note matcher owns; the audio matcher leaves exactly that out."""
    known = channels or {}
    records = FilesRepo(db).get_many(file_id for sound in found.sounds for file_id in sound.files)
    notes = {
        row
        for row, sound in enumerate(found.sounds)
        if any(
            file_id in records
            and looks_like_voice_note(records[file_id].rel_path, sound.seconds, known.get(file_id))
            for file_id in sound.files
        )
    }
    exact = {rows: pair for rows, pair in found.pairs.items() if near_exact(pair)}
    owned = notes.union(*(rows for rows in exact if not notes.isdisjoint(rows)))
    return VoiceSounds(
        frozenset(owned), {rows: pair for rows, pair in exact.items() if owned.issuperset(rows)}
    )


# --------------------------------------------------------------------------- matcher


@dataclass(frozen=True, slots=True)
class VoiceNoteResult:
    """Counts of a finished run. The groups themselves are in the library.

    ``files``: sound files with a fingerprint; ``notes``: of those, the voice notes and their
    copies under other names; ``short``: sound files with too little sound to compare, voice
    notes or not. ``confirmed``: pairs of near-exact copies.
    """

    run: MatchRun
    groups: int
    reclaimable_bytes: int
    files: int
    notes: int
    short: int
    candidates: int
    confirmed: int
    fingerprints: AudioFingerprintSummary = field(default_factory=AudioFingerprintSummary)

    @property
    def unavailable_reason(self) -> str | None:
        """Why ffmpeg could not be used, for people; None when it could."""
        return self.fingerprints.problem


class VoiceNoteMatcher:
    """Groups near-exact copies of voice notes among the present files of enabled roots.

    ``channels``: how many channels a file has, by file id, where that is known. Give the
    audio matcher the same, or the two may disagree about whose a file is. ``finder``: the one
    the audio matcher uses too, so that the pairs are searched once.
    """

    kind = MatchKind.VOICE_NOTE
    name = "voice_note"
    version = 1

    def __init__(
        self,
        db: Database,
        *,
        include_exact: bool = False,
        channels: Mapping[int, int] | None = None,
        workers: int = 0,
        finder: SoundFinder | None = None,
    ) -> None:
        self._db = db
        self._include_exact = include_exact
        self._channels = channels
        self._workers = workers
        self._finder = finder

    def run(self, job: JobContext) -> VoiceNoteResult:
        """Compute lacking fingerprints, compare, and replace the stored voice-note groups.

        A cancelled run leaves the previous groups as they were and keeps the fingerprints.
        """
        fingerprints = ensure_audio_fingerprints(
            self._db, job, media_types=(MediaType.AUDIO,), workers=self._workers
        )
        finder = self._finder or SoundFinder(self._db)
        found = finder.pairs(job)
        with job.stage(STAGE_GROUPS) as stage:
            voice = voice_sounds(self._db, found, self._channels)
            others = frozenset(range(len(found.sounds))) - voice.rows
            what = Grouping(self.kind, voice.pairs, others, near_exact, self._include_exact)
            groups = sound_groups(self._db, finder, found, what, job)
            stage.advance(len(groups))
            job.raise_if_cancelled()
            run = MatchesRepo(self._db).replace_run(
                self.kind,
                checked(groups, job),
                matcher=self.name,
                matcher_version=self.version,
                params={"include_exact": self._include_exact},
            )
        result = VoiceNoteResult(
            run=run,
            groups=len(groups),
            reclaimable_bytes=sum(group.reclaimable_bytes for group in groups),
            files=found.files,
            notes=sum(len(found.sounds[row].files) for row in voice.rows),
            short=found.short,
            candidates=found.candidates,
            confirmed=len(voice.pairs),
            fingerprints=fingerprints,
        )
        log.info(
            "voice notes: %d groups from %d near-exact pairs among %d voice notes (%d sound files)",
            result.groups,
            result.confirmed,
            result.notes,
            result.files,
        )
        return result
