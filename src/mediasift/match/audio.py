"""Copies of one recording among sound files: other formats, bit rates, volumes, small trims.

The pipeline:

1. Sound fingerprints (``hashing/audio_fp.py``) are computed where they are lacking, so a
   second run decodes only new files. Without ffmpeg nothing is decoded; what was
   fingerprinted before is still compared, and ``unavailable_reason`` says why the rest is not.
2. Pairs with the same recording come from ``match/sounds.py``: candidates from an index over
   sampled sub-fingerprints, then a comparison bit by bit. At least ``MIN_COVERAGE`` (80%) of
   the sound of each file must agree with the other, second by second.
3. Groups are stars (:func:`match.similar.star_groups`), centre first, so that likeness does
   not chain. Two members not confirmed against each other are compared directly: what they
   have in common must agree, but may be less than 80% (one trimmed at the start, the other
   at the end).
4. Voice notes and their near-exact copies are the voice-note matcher's (``match/voice.py``)
   and left out here, so no file is in a group of both kinds, whichever ran first.
5. Files that are identical (equal full hashes) are the exact matcher's: a group of nothing
   else is left out unless ``include_exact``, as for pictures and videos.

What is not grouped: another recording of the same tune (other key, tempo or players), an
excerpt with its full song, songs that share an intro, a jingle or a beat, files that are
silent or have less than two seconds of sound. A *quiet* change keeps two files together:
the same song with and without a voice that is far below the music looks like one recording.

Each member's ``distance`` is its bit error rate against the centre, 0 for equal sound and
0.5 for unrelated sound. The confidence of a group is the lowest share of agreeing bits.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from mediasift.core.types import MatchKind, MediaType
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.hashing.audio_fp import (
    MIN_COVERAGE,
    SAME_BER,
    AudioFingerprintSummary,
    ensure_audio_fingerprints,
)
from mediasift.jobs.context import JobContext
from mediasift.match.sounds import Agreement, Grouping, SoundFinder, checked, sound_groups
from mediasift.match.voice import voice_sounds

log = logging.getLogger(__name__)

STAGE_GROUPS = "grouping sound files"


@dataclass(frozen=True, slots=True)
class SimilarAudioResult:
    """Counts of a finished run. The groups themselves are in the library.

    ``files``: sound files with a fingerprint; of those, ``silent`` have no sound and
    ``short`` less than can be compared; ``voice_notes`` are left to the voice-note matcher.
    ``candidates``: pairs compared bit by bit; ``confirmed``: pairs kept. Files with equal
    fingerprints count as one in both.
    """

    run: MatchRun
    groups: int
    reclaimable_bytes: int
    files: int
    silent: int
    short: int
    voice_notes: int
    candidates: int
    confirmed: int
    fingerprints: AudioFingerprintSummary = field(default_factory=AudioFingerprintSummary)

    @property
    def unavailable_reason(self) -> str | None:
        """Why ffmpeg could not be used, for people; None when it could."""
        return self.fingerprints.problem


class SimilarAudioMatcher:
    """Groups copies of one recording among the present sound files of enabled roots.

    ``channels``: how many channels a file has, by file id, where that is known; only used to
    tell voice notes. Give the voice-note matcher the same. ``finder``: the one the voice-note
    matcher uses too, so that the pairs are searched once.
    """

    kind = MatchKind.SIMILAR_AUDIO
    name = "similar_audio"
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

    def run(self, job: JobContext) -> SimilarAudioResult:
        """Compute lacking fingerprints, compare, and replace the stored similar-audio groups.

        A cancelled run leaves the previous groups as they were and keeps the fingerprints.
        """
        fingerprints = ensure_audio_fingerprints(
            self._db, job, media_types=(MediaType.AUDIO,), workers=self._workers
        )
        finder = self._finder or SoundFinder(self._db)
        found = finder.pairs(job)
        with job.stage(STAGE_GROUPS) as stage:
            voice = voice_sounds(self._db, found, self._channels)
            pairs = {
                rows: pair for rows, pair in found.pairs.items() if voice.rows.isdisjoint(rows)
            }
            what = Grouping(self.kind, pairs, voice.rows, _members_agree, self._include_exact)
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
        result = SimilarAudioResult(
            run=run,
            groups=len(groups),
            reclaimable_bytes=sum(group.reclaimable_bytes for group in groups),
            files=found.files,
            silent=found.silent,
            short=found.short,
            voice_notes=sum(len(found.sounds[row].files) for row in voice.rows),
            candidates=found.candidates,
            confirmed=len(pairs),
            fingerprints=fingerprints,
        )
        log.info(
            "similar audio: %d groups from %d confirmed of %d candidate pairs among %d files"
            " (%d without sound, %d too short, %d voice notes, left out)",
            result.groups,
            result.confirmed,
            result.candidates,
            result.files,
            result.silent,
            result.short,
            result.voice_notes,
        )
        return result


def _members_agree(found: Agreement) -> bool:
    """Two members of one group that were not confirmed against each other: what they have
    in common must agree, however much of each it is (the centre holds the rest)."""
    return found.match.ber <= SAME_BER and found.agreed >= MIN_COVERAGE
