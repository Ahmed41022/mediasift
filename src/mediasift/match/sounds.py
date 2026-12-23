"""Pairs of sound files with the same recording, found without comparing every pair.

Shared by the audio matcher (``match/audio.py``) and the voice-note matcher
(``match/voice.py``): both look at the same pairs, so what one leaves to the other never
depends on which ran first.

**Sounds, not files.** Files whose stored fingerprints are equal byte for byte (copies, the
same file with other tags, lossless conversions) are one :class:`Sound`. A thousand retagged
copies are compared once.

**Candidates** come from an index over a sample of sub-fingerprints (:class:`SoundIndex`):

* A copy keeps few of its 32-bit sub-fingerprints whole: 0.2% at AAC 32 kbit/s, 0.3% at Opus
  16 kbit/s (measured on generated songs), but 3% to 8% of any 20 neighbouring bits. So the
  keys are the high, middle and low 20 bits, each kind on its own.
* Which keys are kept depends on the key alone: the ``KEYS`` with the smallest hash of each
  kind (a "bottom-k sketch"). Two copies of about the same length then keep mostly the same
  ones, wherever a trim moved them, which a sample taken every so many seconds would not do.
* A key found in both files votes for the shift that lines the two up. Copies agree on one
  shift; unrelated files share keys at scattered ones. Votes of ``MIN_VOTES`` different
  moments for one shift (or its neighbours) make a candidate. Moments, because the keys of
  one moment stand or fall together: counting keys gave three times as many false candidates.
  Only files whose seconds of sound allow ``MIN_COVERAGE`` of each to be shared are looked up.
* A key found in more than ``COMMON_FILES`` files is left out, and a key counts once per
  file, at its first place. So noise, applause, steady tones, a long note or a jingle used in
  hundreds of files cannot flood the candidates. The price: more than ``COMMON_FILES``
  different encodings of one recording would not be found.

**Confirming** (:func:`confirm`): the shifts voted for are compared bit by bit
(:func:`audio_fp.compare_at`), and the pair must be :func:`audio_fp.same_sound`. That alone
is not enough. The bit error rate is an average, and half a song that agrees perfectly hides
another half that is different: two songs with 70% in common measured 0.15, and two sentences
of a speech synthesiser that differ in two words 0.17, better than many true copies. So the
stretch is also judged **in blocks of a second**: a block agrees when its own bit error rate
is at most ``BLOCK_BER``, and the blocks that agree must hold ``MIN_COVERAGE`` of the sound of
each file. Copies had no block above 0.28 from 32 kbit/s up; the other song's part is at 0.45.
Those blocks together must be within ``COPY_BER``, which is what keeps out the same players in
a neighbouring key. Sounds of a few seconds must also agree in every half second, more
loosely (``SHORT_WORST``).

**Repetitive sound.** In a loop of one or a few notes the moments of attack fill the
fingerprint and the notes hardly show: different loops of the same rhythm differed in as
little as 0.05 of their bits. A sound that repeats itself (:func:`repeats`) therefore needs
to agree in every half second within ``REPEAT_BER``. Copies at a high bit rate do; copies of
such a track at 32 kbit/s are not found.

**Cost.** The index holds two 8-byte entries per key kept: at most 9 KB a file, 90 MB for
10,000 songs, and 25 MB for where each key begins. Fingerprints (21 KB for 4 minutes) are read
twice, a page at a time, and at most about ``CACHE_BYTES`` of them are held; the pairs confirmed
are held too. Measured on 12,000 made-up sounds, two thirds of them songs of 4 minutes: half a
minute, all copies found.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import MatchGroup, MatchKind, MatchMember, MediaType
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.hashing.audio_fp import (
    AUDIO_FP_VERSION,
    BITS,
    FEATURE_AFP,
    HOP_SECONDS,
    MIN_COMPARED_SECONDS,
    MIN_COVERAGE,
    SAME_BER,
    AudioMatch,
    Fingerprint,
    compare,
    compare_at,
    load_fingerprints,
    same_sound,
)
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.jobs.context import JobContext
from mediasift.match.similar import Star, star_groups

log = logging.getLogger(__name__)

STAGE_INDEX = "indexing sound"
STAGE_COMPARE = "comparing sound files"

KEYS = 192
"""Keys kept of each kind per file: one second in nine of a four-minute song, all of a
sound under nine seconds."""
COMMON_FILES = 256
"""Files above which a key says nothing."""
MIN_VOTES = 3
"""Different moments (eight hops, a frame) that must vote for one shift."""
TOP_SHIFTS = 3
"""Best-voted shifts of a pair that are compared, each with its two neighbours."""

BLOCK = 22
"""Sub-fingerprints judged together when looking for what two files share: one second."""
BLOCK_BER = SAME_BER
COPY_BER = 0.21
"""Highest bit error rate of copies over the seconds that agree. Measured: copies from 32
kbit/s up at most 0.20 (as AMR 0.24, so music in AMR is not always found). In 160 pairs of
generated recordings that share most of their notes and drums, the closest had 0.212 (without
the singer) and 0.226 (all but the drums a semitone lower, half a band of the fingerprint)."""
WINDOW = 11
"""Sub-fingerprints of the shortest stretch looked at: half a second, a spoken word."""

SHORT_SECONDS = 10.0
SHORT_WORST = 0.42
"""In a sound shorter than ``SHORT_SECONDS`` no half second may be worse than this: one word
of a short announcement is most of what it says, and little of its length. Copies measured
up to 0.33 from 32 kbit/s up (0.39 as AMR), another word 0.46 and more."""

REPEAT_BER = 0.15
"""Highest bit error rate of any half second between copies of a repetitive sound. Loops with
one note of four or eight changed had a half second of 0.19 and more. The same loop begun at
another beat is within it: that is the same recording, trimmed."""
SELF_BER = 0.25
"""A sound repeats itself when half its seconds are this close to one shortly after.
Measured: loops 0.01 to 0.20; melodies, songs and speech 0.32 and more."""
_REPEAT_LAGS = range(8, 88)
"""Hops looked ahead for a repetition: from a frame (nothing shared) to four seconds."""
_REPEAT_SAMPLES = 24

CACHE_BYTES = 64 << 20
_PAGE = 250  # fingerprints read at once

_MOMENT_BITS = 3
_KEY_BITS = 20
_KIND_SHIFTS = (12, 6, 0)
"""How far a sub-fingerprint is shifted down for the high, middle and low 20 bits."""
_ALL_KEYS = len(_KIND_SHIFTS) << _KEY_BITS
_POSITION_BITS = 21
_ROW_BITS = 21
_MAX_ROWS = 1 << _ROW_BITS
_MAX_POSITION = 1 << _POSITION_BITS  # 27 hours

_Entries = NDArray[np.uint64]


# --------------------------------------------------------------------------- pairs


@dataclass(frozen=True, slots=True)
class Agreement:
    """What two sounds share, seen from ``a`` to ``b``.

    ``match``: how they line up (:class:`audio_fp.AudioMatch`). ``shared_a`` and
    ``shared_b``: the share of the sound of each inside seconds that agree. ``worst``: the
    highest bit error rate of any half second. ``agreed``: the share of the compared sound
    inside seconds that agree, however little of the files that is. ``rate``: the bit error
    rate of those seconds alone. ``extra``: the seconds of sound that one of them has outside
    the stretch both cover, the larger of the two.
    """

    match: AudioMatch
    shared_a: float
    shared_b: float
    worst: float
    agreed: float
    rate: float
    extra: float

    def reversed(self) -> Agreement:
        """The same, seen from ``b`` to ``a``."""
        m = self.match
        turned = AudioMatch(
            -m.offset + 0.0, m.ber, m.overlap, m.compared, m.coverage_b, m.coverage_a
        )
        return Agreement(
            turned, self.shared_b, self.shared_a, self.worst, self.agreed, self.rate, self.extra
        )


def agreement(a: Fingerprint, b: Fingerprint, shifts: Iterable[int]) -> Agreement | None:
    """How ``b`` agrees with ``a`` at the best of ``shifts`` (hops), or None when nothing can
    be compared there."""
    match = compare_at(a, b, shifts)
    if match is None:
        return None
    errors = _errors_along(a, b, _hops(match))
    count = max(1, errors.size // BLOCK)
    edges = np.linspace(0, errors.size, count + 1).astype(np.intp)
    lengths = np.diff(edges)
    wrong = np.add.reduceat(errors, edges[:-1])
    good = wrong <= BLOCK_BER * BITS * lengths
    agreed = int(lengths[good].sum())
    sound_a, sound_b = (int(np.count_nonzero(~fp.silent)) for fp in (a, b))
    outside = max(sound_a * (1 - match.coverage_a), sound_b * (1 - match.coverage_b))
    return Agreement(
        match,
        shared_a=agreed / sound_a,
        shared_b=agreed / sound_b,
        worst=_worst_window(errors),
        agreed=agreed / errors.size,
        rate=int(wrong[good].sum()) / (agreed * BITS) if agreed else 1.0,
        extra=outside * HOP_SECONDS,
    )


def _errors_along(a: Fingerprint, b: Fingerprint, shift: int) -> NDArray[np.int64]:
    """Differing bits of every sub-fingerprint with sound in both, in order of time."""
    start, end = max(0, -shift), min(len(a), len(b) - shift)
    usable = ~(a.silent[start:end] | b.silent[start + shift : end + shift])
    differing = np.bitwise_count(a.values[start:end] ^ b.values[start + shift : end + shift])
    errors: NDArray[np.int64] = differing[usable].astype(np.int64)
    return errors


def _worst_window(errors: NDArray[np.int64]) -> float:
    size = min(WINDOW, errors.size)
    sums = np.concatenate([[0], np.cumsum(errors)])
    return float((sums[size:] - sums[:-size]).max()) / (size * BITS)


def confirm(found: Agreement | None, *, repetitive: bool = False) -> bool:
    """True when the two are one recording, from (nearly) start to end; see the module docs."""
    if found is None or not same_sound(found.match) or found.rate > COPY_BER:
        return False
    if found.match.compared < SHORT_SECONDS and found.worst > SHORT_WORST:
        return False
    if repetitive and found.worst > REPEAT_BER:
        return False
    return min(found.shared_a, found.shared_b) >= MIN_COVERAGE


def repeats(fp: Fingerprint) -> bool:
    """True when most of the sound says little: it repeats itself within four seconds.

    A spread of seconds is compared with what follows each at every lag. Half of them close
    to a later one is enough: the rest of a loop is then no better evidence.
    """
    values = fp.values[~fp.silent]
    lags = range(_REPEAT_LAGS.start, min(_REPEAT_LAGS.stop, values.size - BLOCK))
    if len(lags) == 0:
        return False
    last = values.size - BLOCK - lags[-1]
    starts = np.unique(np.linspace(0, last, _REPEAT_SAMPLES).astype(np.intp))
    windows = np.lib.stride_tricks.sliding_window_view(values, BLOCK)
    seconds = windows[starts]
    later = windows[starts + np.arange(lags.start, lags.stop)[:, None]]  # (lags, starts, BLOCK)
    differing = np.bitwise_count(later ^ seconds).sum(axis=2, dtype=np.int64)
    best = np.minimum(differing.min(axis=0), BLOCK * BITS)
    return float(np.median(best)) <= SELF_BER * BLOCK * BITS


# --------------------------------------------------------------------------- the index


def sketch(fp: Fingerprint) -> _Entries:
    """The keys of a sound that go into the index, each with its first place (packed, row 0).

    Of each kind of key the ``KEYS`` with the smallest hash.
    """
    where = np.flatnonzero(~fp.silent[:_MAX_POSITION])
    values = fp.values[where]
    order = np.arange(len(where), dtype=np.uint64)
    kept = []
    for kind, down in enumerate(_KIND_SHIFTS):
        keys = (values >> np.uint32(down)) & np.uint32((1 << _KEY_BITS) - 1)
        hashes = keys * np.uint32(0x9E3779B1)  # odd, so different keys keep different hashes
        # Sorted with the place behind it, the first of equal hashes is its first place.
        ranked = np.sort((hashes.astype(np.uint64) << np.uint64(32)) | order)
        smallest = ranked >> np.uint64(32)
        fresh = np.concatenate([[True], smallest[1:] != smallest[:-1]])[: len(ranked)]
        chosen = (ranked[fresh][:KEYS] & np.uint64(0xFFFFFFFF)).astype(np.intp)
        packed = keys[chosen].astype(np.uint64) | np.uint64(kind << _KEY_BITS)
        places = where[chosen].astype(np.uint64)
        kept.append((packed << np.uint64(_ROW_BITS + _POSITION_BITS)) | places)
    return np.concatenate(kept)


@dataclass(frozen=True, slots=True)
class Candidate:
    """Two rows that may hold one recording, and the shifts (hops) to compare them at."""

    a: int
    b: int
    shifts: tuple[int, ...]


class SoundIndex:
    """Finds the rows sharing keys at one shift. Rows are in order of their sound's length."""

    def __init__(self, sketches: Sequence[_Entries], lengths: Sequence[int]) -> None:
        """``sketches`` as :func:`sketch` makes them, ``lengths`` the sub-fingerprints with
        sound of each, ascending."""
        if len(sketches) >= _MAX_ROWS:
            raise ValueError(f"at most {_MAX_ROWS - 1} sounds can be compared")
        self._lengths = np.asarray(lengths, dtype=np.int64)
        if np.any(np.diff(self._lengths) < 0):
            raise ValueError("sounds must be in order of length")
        self._starts = np.cumsum([0, *(len(entries) for entries in sketches)])
        self._by_row: _Entries = np.concatenate([np.zeros(0, np.uint64), *sketches])
        rows = np.arange(len(sketches), dtype=np.uint64) << np.uint64(_POSITION_BITS)
        for start, stop, row in zip(self._starts[:-1], self._starts[1:], rows, strict=True):
            self._by_row[start:stop] |= row
        by_key = self._by_row.copy()
        by_key.sort()
        self._by_key = _without_common(by_key)
        # Where the entries of each key begin: a search among millions of them for each key of
        # each sound was most of the time.
        found = np.bincount(_keys_of(self._by_key), minlength=_ALL_KEYS)
        self._first = np.concatenate([[0], np.cumsum(found)])

    def __len__(self) -> int:
        return len(self._lengths)

    def candidates(self, row: int) -> list[Candidate]:
        """Longer (or equal) rows after ``row`` that may be the same recording."""
        mine = self._by_row[self._starts[row] : self._starts[row + 1]]
        longest = math.floor(int(self._lengths[row]) / MIN_COVERAGE + 1e-9)
        stop = int(np.searchsorted(self._lengths, longest, "right"))
        if stop <= row + 1 or mine.size == 0:
            return []
        keys = _keys_of(mine)
        first = self._first[keys]
        counts = self._first[keys + 1] - first
        within = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
        hits = self._by_key[np.repeat(first, counts) + within]
        rows = ((hits >> np.uint64(_POSITION_BITS)) & np.uint64(_MAX_ROWS - 1)).astype(np.int64)
        wanted = np.flatnonzero((rows > row) & (rows < stop))
        if wanted.size == 0:
            return []
        position = np.uint64(_MAX_POSITION - 1)
        mine_at = np.repeat((mine & position).astype(np.int64), counts)[wanted]
        shifts = (hits[wanted] & position).astype(np.int64) - mine_at
        return _voted(row, rows[wanted], shifts, mine_at)


def _keys_of(entries: _Entries) -> NDArray[np.int32]:
    """The key of each entry, the kind in front."""
    return (entries >> np.uint64(_ROW_BITS + _POSITION_BITS)).astype(np.int32)


def _without_common(entries: _Entries) -> _Entries:
    """Sorted entries without those of common keys."""
    if entries.size == 0:
        return entries
    keys = _keys_of(entries)
    first = np.flatnonzero(np.concatenate([[True], keys[1:] != keys[:-1]]))
    counts = np.diff(np.append(first, entries.size))
    return entries[np.repeat(counts <= COMMON_FILES, counts)]


def _voted(
    row: int, rows: NDArray[np.int64], shifts: NDArray[np.int64], places: NDArray[np.int64]
) -> list[Candidate]:
    """The rows for which ``MIN_VOTES`` moments of ``row`` agree on a shift, give or take one.

    A vote is packed as (row, shift, moment) and the votes sorted, so most rows are ruled out
    by one subtraction: no three votes of theirs lie within three neighbouring shifts.
    """
    moment_bits = _POSITION_BITS - _MOMENT_BITS
    lines = (rows << (_POSITION_BITS + 1)) + shifts + _MAX_POSITION
    votes = np.sort((lines << moment_bits) | (places >> _MOMENT_BITS))
    lines = votes >> moment_bits
    near = np.flatnonzero(lines[MIN_VOTES - 1 :] - lines[: 1 - MIN_VOTES] <= 2)
    if near.size == 0:
        return []
    centres = np.unique(np.concatenate([lines[near], lines[near] + 1]))
    starts = np.searchsorted(lines, centres - 1, "left")
    stops = np.searchsorted(lines, centres + 1, "right")
    moments = votes & ((1 << moment_bits) - 1)
    ranked: dict[int, list[tuple[int, int]]] = {}
    for centre, start, stop in zip(centres.tolist(), starts, stops, strict=True):
        agreed = int(np.unique(moments[start:stop]).size)
        if agreed >= MIN_VOTES:
            other, shift = divmod(centre, 2 * _MAX_POSITION)
            ranked.setdefault(other, []).append((-agreed, shift - _MAX_POSITION))
    return [
        Candidate(row, other, tuple(shift for _, shift in sorted(found)[:TOP_SHIFTS]))
        for other, found in sorted(ranked.items())
    ]


# --------------------------------------------------------------------------- the library


@dataclass(frozen=True, slots=True)
class Sound:
    """The files (ids, ascending) that share one fingerprint; ``length`` in sub-fingerprints
    and ``sound`` in those of them that are not silent."""

    files: tuple[int, ...]
    length: int
    sound: int

    @property
    def seconds(self) -> float:
        """How long it is, silence included."""
        return self.length * HOP_SECONDS

    @property
    def sound_seconds(self) -> float:
        return self.sound * HOP_SECONDS


@dataclass(slots=True)
class SoundPairs:
    """The sounds of a library in order of their length, and the pairs that are one recording.

    ``pairs`` by (smaller row, larger row), seen from the smaller. ``files`` counts the files
    with a fingerprint; ``silent`` those of them without sound, ``short`` those with less
    than can be compared: neither is in ``sounds``. ``candidates``: pairs compared.
    """

    sounds: list[Sound]
    pairs: dict[tuple[int, int], Agreement] = field(default_factory=dict)
    files: int = 0
    silent: int = 0
    short: int = 0
    candidates: int = 0

    def between(self, a: int, b: int) -> Agreement | None:
        """The confirmed pair seen from ``a`` to ``b``, or None."""
        if a < b:
            return self.pairs.get((a, b))
        found = self.pairs.get((b, a))
        return None if found is None else found.reversed()


class SoundFinder:
    """Loads the sounds of a library and finds the pairs with the same recording.

    One finder may be given to both matchers when they run one after the other on the same
    library: the pairs are then searched once (:meth:`pairs`). Make a new one after a scan.
    """

    def __init__(self, db: Database) -> None:
        self._db = db
        self._cache: dict[int, Fingerprint] = {}
        self._cached = 0
        self._repeats: dict[int, bool] = {}
        self._sounds: list[Sound] = []
        self._found: SoundPairs | None = None

    def pairs(self, job: JobContext) -> SoundPairs:
        """What :meth:`find` found the last time, or finds now. Nobody may change it."""
        if self._found is None:
            self._found = self.find(job)
        return self._found

    def find(self, job: JobContext) -> SoundPairs:
        """Every pair of present sound files of enabled roots that is one recording."""
        with job.stage(STAGE_INDEX) as stage:
            found, index = self._load(job, stage.advance)
        self._sounds = found.sounds
        with job.stage(STAGE_COMPARE, len(found.sounds)) as stage:
            for row in range(len(index)):
                job.raise_if_cancelled()
                for candidate in index.candidates(row):
                    job.raise_if_cancelled()
                    found.candidates += 1
                    agreed = self._compare(candidate)
                    if agreed is not None:
                        found.pairs[(candidate.a, candidate.b)] = agreed
                stage.advance()
        return found

    def check(self, a: int, b: int) -> Agreement | None:
        """How two rows agree at the best of every shift, not judged. For the few pairs that
        matter although they were not confirmed; None when nothing can be compared."""
        first, second = self._fingerprint(a), self._fingerprint(b)
        if first is None or second is None:
            return None
        lined_up = compare(first, second, max_offset=None)
        return None if lined_up is None else agreement(first, second, [_hops(lined_up)])

    # --- comparing ---

    def _compare(self, candidate: Candidate) -> Agreement | None:
        first, second = self._fingerprint(candidate.a), self._fingerprint(candidate.b)
        if first is None or second is None:
            return None
        shifts = sorted({shift + step for shift in candidate.shifts for step in (-1, 0, 1)})
        return self._confirmed(candidate.a, candidate.b, agreement(first, second, shifts))

    def _confirmed(self, a: int, b: int, found: Agreement | None) -> Agreement | None:
        if not confirm(found):
            return None
        repetitive = self._is_repetitive(a) or self._is_repetitive(b)
        return found if confirm(found, repetitive=repetitive) else None

    def _is_repetitive(self, row: int) -> bool:
        known = self._repeats.get(row)
        if known is None:
            fingerprint = self._fingerprint(row)
            known = self._repeats[row] = fingerprint is not None and repeats(fingerprint)
        return known

    def _fingerprint(self, row: int) -> Fingerprint | None:
        """The fingerprint of a row, the most recently used ones kept in memory. None when
        the file changed or went away since it was indexed."""
        found = self._cache.pop(row, None)
        if found is None:
            file_id = self._sounds[row].files[0]
            found = load_fingerprints(self._db, [file_id]).get(file_id)
            if found is None or len(found) != self._sounds[row].length:
                return None
            self._cached += _bytes(found)
        self._cache[row] = found
        while self._cached > CACHE_BYTES and len(self._cache) > 2:
            self._cached -= _bytes(self._cache.pop(next(iter(self._cache))))
        return found

    # --- loading ---

    def _load(
        self, job: JobContext, advance: Callable[[int], None]
    ) -> tuple[SoundPairs, SoundIndex]:
        """Read every stored fingerprint once: the sounds, and the index over them."""
        found = SoundPairs([])
        heard: list[_Heard] = []
        known: dict[bytes, _Heard] = {}
        values = FeaturesRepo(self._db).iter_values(
            FEATURE_AFP, AUDIO_FP_VERSION, [MediaType.AUDIO], page_size=_PAGE
        )
        for file_id, value in values:
            job.raise_if_cancelled()
            advance(1)
            found.files += 1
            key = hashlib.blake2b(value, digest_size=32).digest()
            sound = known.get(key)
            if sound is None:
                sound = known[key] = _hear(file_id, value)
                heard.append(sound)
            sound.files.append(file_id)
        sounds: list[Sound] = []
        sketches: list[_Entries] = []
        for sound in heard:
            if sound.entries is not None:
                sounds.append(Sound(tuple(sound.files), sound.length, sound.audible))
                sketches.append(sound.entries)
            elif sound.audible == 0:
                found.silent += len(sound.files)
            elif sound.audible > 0:
                found.short += len(sound.files)
        order = sorted(range(len(sounds)), key=lambda at: (sounds[at].sound, sounds[at].files))
        found.sounds = [sounds[at] for at in order]
        index = SoundIndex([sketches[at] for at in order], [s.sound for s in found.sounds])
        return found, index


@dataclass(slots=True)
class _Heard:
    """A stored fingerprint and the files (ids, ascending) that have it. ``entries`` are its
    keys, None when it cannot be compared; ``audible`` is -1 when it cannot even be read."""

    length: int
    audible: int
    entries: _Entries | None
    files: list[int] = field(default_factory=list)


def _hear(file_id: int, value: bytes) -> _Heard:
    try:
        fingerprint = Fingerprint.from_bytes(value)
    except ValueError as exc:  # only a damaged database
        log.warning("unreadable audio fingerprint of file %d: %s", file_id, exc)
        return _Heard(0, -1, None)
    audible = int(np.count_nonzero(~fingerprint.silent))
    enough = audible * HOP_SECONDS >= MIN_COMPARED_SECONDS
    return _Heard(len(fingerprint), audible, sketch(fingerprint) if enough else None)


def _hops(match: AudioMatch) -> int:
    return round(match.offset / HOP_SECONDS)


def _bytes(fingerprint: Fingerprint) -> int:
    return int(fingerprint.values.nbytes + fingerprint.silent.nbytes)


# --------------------------------------------------------------------------- groups


@dataclass(frozen=True, slots=True)
class Grouping:
    """What to group: the ``pairs`` that count, and when two members may share a centre.

    ``left_out``: rows that are not grouped at all, not even the files of one sound.
    ``agree`` judges two members that are not in ``pairs`` (see :meth:`SoundFinder.check`).
    """

    kind: MatchKind
    pairs: Mapping[tuple[int, int], Agreement]
    left_out: frozenset[int]
    agree: Callable[[Agreement], bool]
    include_exact: bool = False


def sound_groups(
    db: Database, finder: SoundFinder, found: SoundPairs, what: Grouping, job: JobContext
) -> list[MatchGroup]:
    """The groups to store: stars (:func:`similar.star_groups`) of sounds, all files of each.

    Files with equal fingerprints come along with their sound at distance 0; two or more of
    them are a group of their own when their sound is in no star. A group whose files are all
    identical (equal full hashes, as the exact matcher stores them) is that matcher's and left
    out, unless ``include_exact``. Which copies are in a star with others does not matter:
    they meet through a third file, as in the other matchers.
    """
    graph: dict[int, dict[int, float]] = {}
    for (a, b), pair in what.pairs.items():
        graph.setdefault(a, {})[b] = pair.match.ber
        graph.setdefault(b, {})[a] = pair.match.ber

    def compatible(a: int, b: int) -> bool:
        if (min(a, b), max(a, b)) in what.pairs:
            return True
        between = finder.check(a, b)
        return between is not None and what.agree(between)

    stars = [star for star in star_groups(graph, compatible, job.cancel) if star.members]
    placed = {row for star in stars for row in (star.centre, *(m for m, _ in star.members))}
    stars += [
        Star(row, ())
        for row, sound in enumerate(found.sounds)
        if len(sound.files) > 1 and row not in placed and row not in what.left_out
    ]
    job.raise_if_cancelled()
    ids = [file_id for star in stars for file_id in _files(star, found)]
    sizes = {i: r.signature.size for i, r in FilesRepo(db).get_many(ids).items()}
    full = FeaturesRepo(db).get_many(ids, FEATURE_FULL, FULL_VERSION)
    groups = []
    for star in stars:
        contents = {full.get(file_id, file_id) for file_id in _files(star, found)}
        if len(contents) > 1 or what.include_exact:
            groups.append(_match_group(what.kind, star, found, sizes))
    return groups


def _files(star: Star, found: SoundPairs) -> Iterator[int]:
    for row in (star.centre, *(member for member, _ in star.members)):
        yield from found.sounds[row].files


def _match_group(
    kind: MatchKind, star: Star, found: SoundPairs, sizes: Mapping[int, int]
) -> MatchGroup:
    """The stored group: the centre first, then every other file with its evidence.

    Which file is kept is not known here, so ``reclaimable_bytes`` assumes the largest stays.
    The confidence is the share of agreeing bits of the member that agrees least.
    """
    centre = found.sounds[star.centre]
    members = [MatchMember(centre.files[0], 0.0, {"centre": True})]
    same = _evidence(0.0, 0.0, centre.sound_seconds, 1.0, 1.0)
    members += [MatchMember(file_id, 0.0, same) for file_id in centre.files[1:]]
    for row, distance in star.members:
        pair = found.between(star.centre, row)
        assert pair is not None  # every member is confirmed against its centre
        evidence = _evidence(
            pair.match.ber, pair.match.offset, pair.match.compared, pair.shared_b, pair.shared_a
        )
        members += [
            MatchMember(file_id, _r(distance), evidence) for file_id in found.sounds[row].files
        ]
    member_sizes = [sizes.get(member.file_id, 0) for member in members]
    return MatchGroup(
        kind=kind,
        members=tuple(members),
        confidence=_r(1.0 - max((distance for _, distance in star.members), default=0.0)),
        reclaimable_bytes=sum(member_sizes) - max(member_sizes),
    )


def _evidence(
    ber: float, offset: float, compared: float, coverage: float, centre: float
) -> dict[str, Any]:
    """The numbers that decided, seen from the centre.

    ``ber``: share of differing bits. ``offset``: seconds to add to a time in the centre to
    find the same moment in this file. ``compared``: seconds with sound in both.
    ``coverage`` and ``centre_coverage``: the share of the sound of this file, and of the
    centre, that the two have in common.
    """
    return {
        "ber": _r(ber),
        "offset": _r(offset),
        "compared": _r(compared),
        "coverage": _r(coverage),
        "centre_coverage": _r(centre),
    }


def _r(value: float) -> float:
    return round(float(value), 3)


def checked(groups: Iterable[MatchGroup], job: JobContext) -> Iterator[MatchGroup]:
    """The groups, stopping the store (and keeping the previous run) on cancel."""
    for group in groups:
        job.raise_if_cancelled()
        yield group
    job.raise_if_cancelled()
