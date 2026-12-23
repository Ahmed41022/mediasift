"""Fingerprints of sound, to recognise the same recording after it was re-encoded or edited.

The scheme is the Haitsma-Kalker ("Philips") audio fingerprint, written here in NumPy on
PCM that ffmpeg decodes (``core.ffmpeg.audio``). Chromaprint's ``fpcalc`` would need a
second program that is installed nowhere here; this is MIT code with no new dependency.

How a fingerprint is made, and why these numbers:

* **Mono at 5512 Hz** (:data:`SAMPLE_RATE`). Only 300-2000 Hz is looked at, which a 5512 Hz
  signal holds with room to spare (its Nyquist frequency is 2756 Hz); ffmpeg's resampler
  filters out the rest. A quarter of the usual 22 kHz means a quarter of the samples to
  move through a pipe and transform, close to the 5 kHz the original scheme was built for.
* **Frames of 2048 samples (0.37 s), one every 256 samples (46 ms)**, Hann windowed. Long
  frames see notes rather than codec details; a hop of an eighth of a frame keeps
  neighbouring frames so alike that a copy whose start falls between two hops still gives
  mostly the same bits. Philips used a 1/32 hop, four times the data for little gain at
  these lengths; Chromaprint uses about 1/3 with a different, learned feature set. Stored,
  that is 86 bytes per second of sound: 5 KB for a minute, 310 KB for an hour.
* **33 bands, logarithmically spaced from 300 to 2000 Hz.** That range is where both a
  phone microphone and a 32 kbit/s encoder keep most detail and where voices and melodies
  carry their energy; log spacing follows how pitch works, so a note moves by the same
  number of bands wherever it is.
* **32 bits per frame step.** Bit ``m`` of sub-fingerprint ``n`` is 1 when
  ``(E[n+1, m] - E[n+1, m+1]) - (E[n, m] - E[n, m+1]) > 0``, ``E`` being band energy: the
  sign of a difference across frequency, differenced across time. Only signs are kept, so a
  louder or quieter copy gives the same bits, and an equaliser or encoder that changes the
  balance a little flips few of them. Bit 0 (band 0) is the most significant bit.
* **Silence flags.** A frame whose 300-2000 Hz level is under :data:`SILENCE_DB` (dB below
  full scale) is silent, and a sub-fingerprint is silent when either of its two frames is.
  Bits of silence are rounding noise: they are never counted as evidence, either way.

Two fingerprints are compared by their **bit error rate** (BER) at the time offset that fits
best: the share of differing bits over the sub-fingerprints that have sound in both. Two
unrelated sounds differ in about half their bits; copies of one sound in far fewer. The
thresholds below come from measuring both on generated sound (see ``tests/hashing``).

Arithmetic is float64 NumPy, so equal samples give equal fingerprints.
"""

from __future__ import annotations

import logging
import math
import struct
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from mediasift.core import ffmpeg
from mediasift.core.types import FileRecord, MediaType
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.hashing.store import FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext

log = logging.getLogger(__name__)

FEATURE_AFP = "afp"
AUDIO_FP_VERSION = 1
VERSIONS: Mapping[str, int] = {FEATURE_AFP: AUDIO_FP_VERSION}

STAGE_AUDIO = "audio fingerprints"

SAMPLE_RATE = 5512
FRAME = 2048
HOP = 256
HOP_SECONDS = HOP / SAMPLE_RATE
"""Time between two sub-fingerprints: the resolution of every offset."""

LOW_HZ = 300.0
HIGH_HZ = 2000.0
BANDS = 33
BITS = BANDS - 1

SILENCE_DB = -55.0
"""Frames quieter than this (300-2000 Hz, dB below a full-scale sine's mean square) are silent.

Speech and music sit around -15 to -35 dB; the hiss of a quiet room recorded by a phone,
and what an encoder leaves of silence, sit well below. A copy turned down by 6 dB keeps
almost all of its frames above it.
"""

MIN_COMPARED_SECONDS = 2.0
"""Less sound in common than this is never reported as a match: too few bits to judge.

With 1 s, two different generated tunes that end and begin on the same note matched at a
bit error rate of 0.10; from 2 s on, unrelated sounds never came under 0.35.
"""

SAME_BER = 0.30
"""Highest bit error rate of copies of one sound.

Measured on generated music (``tests/hashing/test_audio_fp*.py``): copies re-encoded to AAC
32 kbit/s, Opus 24 kbit/s and MP3 32 kbit/s, resampled, 6 dB quieter, starting 0.4 s later,
under another picture or trimmed gave 0.00 to 0.21 (AAC 32k the worst). Unrelated tunes and
noise, encoded copies included, gave 0.375 and more at their best offset, in 130 pairs.
0.30 leaves room on both sides.
"""

MIN_COVERAGE = 0.8
"""Share of the sound of a file the matched stretch must hold, for each file that must be
covered: both for :func:`same_sound`, the part for :func:`sound_within`. A copy cut by a
fifth is still the same video; less than that is a clip of it."""

_BATCH_FRAMES = 256
"""Frames transformed at once: bounds the memory of a long recording to a few megabytes."""

_BRUTE_OFFSETS = 4096
_BRUTE_WORK = 20_000_000
"""Up to these many offsets, and offsets x frames, every offset is tried; beyond, candidates
come from looking up halves of sub-fingerprints (see :func:`_candidate_shifts`)."""

_TOP_OFFSETS = 8
_KEY_REPEAT_LIMIT = 64
"""A half-fingerprint more common than this in one track says nothing about where it is."""

_MAGIC = b"AFP"
_HEADER = struct.Struct(">3sBI")


# --------------------------------------------------------------------------- the fingerprint


@dataclass(frozen=True, slots=True, eq=False)
class Fingerprint:
    """Sub-fingerprints (``uint32``) and their silence flags, one every :data:`HOP_SECONDS`.

    Sub-fingerprint ``n`` describes the sound from ``times[n]`` to ``times[n] + (FRAME + HOP)
    / SAMPLE_RATE`` seconds. An empty fingerprint, or one that is silent throughout, means
    "no sound": the file has no audio stream, or nothing audible in it, and is never matched.
    """

    values: NDArray[np.uint32]
    silent: NDArray[np.bool_]

    def __post_init__(self) -> None:
        if self.values.shape != self.silent.shape or self.values.ndim != 1:
            raise ValueError("values and silence flags must be one-dimensional and equal")

    @classmethod
    def empty(cls) -> Fingerprint:
        """The fingerprint of a file without sound."""
        return cls(np.zeros(0, np.uint32), np.zeros(0, np.bool_))

    def __len__(self) -> int:
        return int(self.values.shape[0])

    @property
    def times(self) -> NDArray[np.float64]:
        """Start of each sub-fingerprint in seconds."""
        return np.arange(len(self), dtype=np.float64) * HOP_SECONDS

    @property
    def duration(self) -> float:
        """Seconds of sound described, one hop per sub-fingerprint."""
        return len(self) * HOP_SECONDS

    @property
    def has_sound(self) -> bool:
        """False for "no sound": nothing to compare."""
        return bool(len(self)) and not bool(self.silent.all())

    @property
    def sound_seconds(self) -> float:
        """Seconds of sub-fingerprints that are not silent."""
        return int(np.count_nonzero(~self.silent)) * HOP_SECONDS

    def to_bytes(self) -> bytes:
        """``AFP``, the version, the count, the values (little-endian) and the packed flags."""
        header = _HEADER.pack(_MAGIC, AUDIO_FP_VERSION, len(self))
        values = self.values.astype("<u4").tobytes()
        return header + values + np.packbits(self.silent).tobytes()

    @classmethod
    def from_bytes(cls, data: bytes) -> Fingerprint:
        """Read :meth:`to_bytes` output; ``ValueError`` when it is not that, or another version."""
        if len(data) < _HEADER.size:
            raise ValueError("not an audio fingerprint: too short")
        magic, version, count = _HEADER.unpack_from(data)
        if magic != _MAGIC:
            raise ValueError("not an audio fingerprint")
        if version != AUDIO_FP_VERSION:
            raise ValueError(f"audio fingerprint version {version}, expected {AUDIO_FP_VERSION}")
        flags = (count + 7) // 8
        if len(data) != _HEADER.size + 4 * count + flags:
            raise ValueError("audio fingerprint of the wrong length")
        start = _HEADER.size
        values = np.frombuffer(data, "<u4", count, start).astype(np.uint32)
        packed = np.frombuffer(data, np.uint8, flags, start + 4 * count)
        silent = np.unpackbits(packed, count=count).astype(np.bool_)
        return cls(values, silent)


NO_SOUND = Fingerprint.empty().to_bytes()
"""The stored value of a file without an audio stream, or whose sound is silent throughout."""


@cache
def _band_edges() -> NDArray[np.intp]:
    """FFT bin where each band starts, and where the last one ends (``BANDS + 1`` values)."""
    hz = np.geomspace(LOW_HZ, HIGH_HZ, BANDS + 1)
    edges = np.rint(hz * FRAME / SAMPLE_RATE).astype(np.intp)
    if np.any(np.diff(edges) < 1):
        raise AssertionError("every band must hold at least one FFT bin")
    return edges


@cache
def _window() -> NDArray[np.float64]:
    return np.hanning(FRAME)


@cache
def _silence_energy() -> float:
    """Band energy (sum of squared FFT magnitudes) of a frame at :data:`SILENCE_DB`.

    By Parseval, a signal of mean square ``p`` gives ``FRAME * sum(window²) * p / 2`` in the
    positive half of the spectrum. 0 dB is a full-scale sine (mean square 1/2).
    """
    power = 0.5 * 10 ** (SILENCE_DB / 10)
    return float(FRAME * np.sum(_window() ** 2) * power / 2)


def _band_energies(samples: NDArray[np.int16], frames: int) -> NDArray[np.float64]:
    """Energy of each band in each of ``frames`` frames of ``samples`` (``frames x BANDS``).

    Samples are scaled to -1..1, so energies compare with :func:`_silence_energy`.
    """
    edges = _band_edges()
    view = np.lib.stride_tricks.sliding_window_view(samples, FRAME)[::HOP][:frames]
    spectrum = np.fft.rfft(view * (_window() / 32768.0), axis=1)[:, edges[0] : edges[-1]]
    power = spectrum.real**2 + spectrum.imag**2
    return np.add.reduceat(power, edges[:-1] - edges[0], axis=1)


def _bits(energies: NDArray[np.float64]) -> NDArray[np.uint32]:
    """Sub-fingerprints of consecutive frames: one fewer than there are rows of energies."""
    across = energies[:, :-1] - energies[:, 1:]
    bits = (across[1:] - across[:-1]) > 0
    packed = np.packbits(bits, axis=1, bitorder="big")
    return packed.view(">u4").reshape(-1).astype(np.uint32)


class Fingerprinter:
    """Makes a fingerprint from PCM given in pieces of any size, keeping only a frame of it.

    Long recordings are decoded a second at a time; what is kept is one frame of samples,
    the energies of the last frame, and the fingerprint itself (1/128 of the PCM's size).
    """

    def __init__(self) -> None:
        self._pending = np.zeros(0, np.int16)
        self._last_energies = np.zeros((0, BANDS), np.float64)
        self._last_loud = np.zeros(0, np.bool_)
        self._values: list[NDArray[np.uint32]] = []
        self._silent: list[NDArray[np.bool_]] = []

    def feed(self, pcm: NDArray[np.int16] | bytes) -> None:
        """Add samples: mono, signed 16-bit (bytes are little-endian), at :data:`SAMPLE_RATE`."""
        samples = _as_samples(pcm)
        if samples.size == 0:
            return
        self._pending = np.concatenate([self._pending, samples])
        while (frames := min(_BATCH_FRAMES, _frame_count(self._pending.size))) > 0:
            self._add(_band_energies(self._pending, frames))
            self._pending = self._pending[frames * HOP :]

    def _add(self, energies: NDArray[np.float64]) -> None:
        """Add the sub-fingerprints between the last frame seen and these new frames."""
        loud = energies.sum(axis=1) >= _silence_energy()
        energies = np.concatenate([self._last_energies, energies])
        loud = np.concatenate([self._last_loud, loud])
        if energies.shape[0] >= 2:
            self._values.append(_bits(energies))
            self._silent.append(~(loud[1:] & loud[:-1]))
        self._last_energies, self._last_loud = energies[-1:], loud[-1:]

    def finish(self) -> Fingerprint:
        """The fingerprint of everything fed. Samples short of a whole frame are left out."""
        if not self._values:
            return Fingerprint.empty()
        return Fingerprint(np.concatenate(self._values), np.concatenate(self._silent))


def _frame_count(samples: int) -> int:
    return 0 if samples < FRAME else (samples - FRAME) // HOP + 1


def _as_samples(pcm: NDArray[np.int16] | bytes) -> NDArray[np.int16]:
    """Samples in machine order. A trailing odd byte (half a sample) is dropped."""
    if isinstance(pcm, bytes | bytearray | memoryview):
        raw = bytes(pcm)
        return np.frombuffer(raw[: len(raw) - len(raw) % 2], "<i2").astype(np.int16)
    array = np.asarray(pcm)
    if array.dtype != np.int16 or array.ndim != 1:
        raise ValueError("PCM must be a one-dimensional int16 array")
    return array


def compute_fingerprint(pcm: NDArray[np.int16] | bytes, rate: int) -> Fingerprint:
    """The fingerprint of mono 16-bit PCM at ``rate`` Hz, which must be :data:`SAMPLE_RATE`.

    Resampling is left to ffmpeg, which filters properly; doing it here would only make
    fingerprints of the same sound depend on where it was resampled.
    """
    if rate != SAMPLE_RATE:
        raise ValueError(f"PCM must be at {SAMPLE_RATE} Hz, not {rate}")
    fingerprinter = Fingerprinter()
    fingerprinter.feed(pcm)
    return fingerprinter.finish()


# --------------------------------------------------------------------------- comparing


@dataclass(frozen=True, slots=True)
class AudioMatch:
    """How ``b`` lines up with ``a`` at the offset that fits best.

    ``offset``: seconds to add to a time in ``a`` to find the same moment in ``b``. A copy of
    ``a`` with 0.4 s more in front gives +0.4; ``a`` cut out of ``b`` at 10 s gives +10.
    ``ber``: share of differing bits over the sub-fingerprints with sound in both.
    ``overlap``: seconds the two share at that offset; ``compared``: of those, the seconds
    with sound in both, which is the evidence. ``coverage_a`` and ``coverage_b``: the share
    of the sound of each (its sub-fingerprints that are not silent) inside the overlap.
    Silence counts for neither: a copy with a silent second added in front still covers
    all of the original's sound.
    """

    offset: float
    ber: float
    overlap: float
    compared: float
    coverage_a: float
    coverage_b: float


def compare(a: Fingerprint, b: Fingerprint, *, max_offset: float | None) -> AudioMatch | None:
    """Where ``b`` fits ``a`` best, within ``max_offset`` seconds either way (None: anywhere).

    None when either has no sound, or no offset leaves :data:`MIN_COMPARED_SECONDS` of sound
    in common. Whether the result means "the same sound" is for :func:`same_sound` and
    :func:`sound_within` to say. Offsets are found to one hop (:data:`HOP_SECONDS`).

    Offsets are ranked by how unlikely their agreement is by chance (bits agreeing beyond
    half, in standard deviations), not by the bit error rate alone: a few seconds that
    happen to agree must not beat a long stretch that agrees almost as well.
    """
    if max_offset is not None and (not math.isfinite(max_offset) or max_offset < 0):
        raise ValueError("max_offset must be zero or more")
    if not a.has_sound or not b.has_sound:
        return None
    low, high = _shift_range(len(a), len(b), max_offset)
    return _best_of(a, b, _candidate_shifts(a, b, low, high))


def compare_at(a: Fingerprint, b: Fingerprint, shifts: Iterable[int]) -> AudioMatch | None:
    """:func:`compare` at the given shifts only, in hops (``a[i]`` against ``b[i + shift]``).

    For a caller that already knows where the two may line up, such as an index over many
    fingerprints: a comparison costs a few passes over the shorter one instead of a search.
    Try the neighbours of a shift too, as a copy may start between two hops.
    """
    if not a.has_sound or not b.has_sound:
        return None
    return _best_of(a, b, shifts)


def _best_of(a: Fingerprint, b: Fingerprint, shifts: Iterable[int]) -> AudioMatch | None:
    """The match at the shift whose agreement is least likely by chance (see ``compare``)."""
    best: tuple[float, int, int, int] | None = None
    for shift in shifts:
        found = _errors_at(a, b, shift)
        if found is None:
            continue
        errors, compared = found
        score = (compared * BITS / 2 - errors) / math.sqrt(compared * BITS / 4)
        if best is None or score > best[0]:
            best = (score, shift, errors, compared)
    if best is None:
        return None
    _, shift, errors, compared = best
    start, end = max(0, -shift), min(len(a), len(b) - shift)
    return AudioMatch(
        offset=shift * HOP_SECONDS,
        ber=errors / (compared * BITS),
        overlap=(end - start) * HOP_SECONDS,
        compared=compared * HOP_SECONDS,
        coverage_a=_sound_share(a.silent, start, end),
        coverage_b=_sound_share(b.silent, start + shift, end + shift),
    )


def _sound_share(silent: NDArray[np.bool_], start: int, end: int) -> float:
    """Share of the sub-fingerprints with sound that lie from ``start`` to ``end``."""
    return int(np.count_nonzero(~silent[start:end])) / int(np.count_nonzero(~silent))


def same_sound(
    match: AudioMatch | None, *, max_ber: float = SAME_BER, min_coverage: float = MIN_COVERAGE
) -> bool:
    """True when ``a`` and ``b`` carry the same sound from (nearly) start to end.

    The bits must agree well enough (``max_ber``) and the stretch they share must cover at
    least ``min_coverage`` of each, so a short clip is not "the same" as the film it is from.
    """
    return (
        match is not None
        and match.ber <= max_ber
        and match.coverage_a >= min_coverage
        and match.coverage_b >= min_coverage
    )


def sound_within(
    match: AudioMatch | None, *, max_ber: float = SAME_BER, min_coverage: float = MIN_COVERAGE
) -> bool:
    """True when the sound of ``a`` is found inside ``b``: a clip, or a trimmed recording.

    Only ``a`` must be covered; ``match.offset`` then says where ``a`` starts in ``b``.
    """
    return match is not None and match.ber <= max_ber and match.coverage_a >= min_coverage


def _shift_range(len_a: int, len_b: int, max_offset: float | None) -> tuple[int, int]:
    """Shifts ``k`` (``a[i]`` against ``b[i + k]``) that leave both sides some overlap.

    ``max_offset`` is rounded up to whole hops, so that an offset between two steps is in.
    """
    low, high = -(len_a - 1), len_b - 1
    if max_offset is not None:
        steps = math.ceil(max_offset / HOP_SECONDS - 1e-9)
        low, high = max(low, -steps), min(high, steps)
    return low, high


def _errors_at(a: Fingerprint, b: Fingerprint, shift: int) -> tuple[int, int] | None:
    """Differing bits and the number of sub-fingerprints compared, at ``shift``.

    None when fewer than :data:`MIN_COMPARED_SECONDS` of them have sound in both.
    """
    start, end = max(0, -shift), min(len(a), len(b) - shift)
    if end - start < _min_compared():
        return None
    usable = ~(a.silent[start:end] | b.silent[start + shift : end + shift])
    compared = int(np.count_nonzero(usable))
    if compared < _min_compared():
        return None
    differing = np.bitwise_count(a.values[start:end] ^ b.values[start + shift : end + shift])
    return int(differing[usable].sum(dtype=np.int64)), compared


@cache
def _min_compared() -> int:
    return math.ceil(MIN_COMPARED_SECONDS / HOP_SECONDS)


def _candidate_shifts(a: Fingerprint, b: Fingerprint, low: int, high: int) -> list[int]:
    """Every shift when that is cheap enough, else the likeliest few from lookups.

    The lookup is the Philips one made robust: each sub-fingerprint with sound is split into
    two 16-bit halves, and a half of ``b`` equal to a half of ``a`` votes for the shift that
    lines them up. Copies share many halves even at a bit error rate of 0.25 (a half survives
    whole one time in a hundred), unrelated sound shares about one per offset by chance.
    The best-voted shifts and their neighbours (a copy may fall between two hops) are
    returned to be checked bit by bit.
    """
    count = high - low + 1
    if count <= 0:
        return []
    if count <= _BRUTE_OFFSETS and count * min(len(a), len(b)) <= _BRUTE_WORK:
        return list(range(low, high + 1))
    votes = _votes(a, b, low, high)
    ranked = np.argsort(votes, kind="stable")[::-1][:_TOP_OFFSETS]
    ranked = ranked[votes[ranked] > 0] + low
    near = {int(s) + d for s in ranked for d in (-1, 0, 1)}
    return sorted(s for s in near if low <= s <= high)


_HALF_KEYS = 1 << 17
_MAX_PAIRS = 4_000_000


def _halves(fp: Fingerprint) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
    """Keys of the two halves of every sub-fingerprint with sound (high: 0..65535, low: above)."""
    where = np.flatnonzero(~fp.silent).astype(np.int64)
    values = fp.values[where].astype(np.int64)
    keys = np.concatenate([values >> 16, (values & 0xFFFF) | 0x10000])
    return keys, np.concatenate([where, where])


def _votes(a: Fingerprint, b: Fingerprint, low: int, high: int) -> NDArray[np.int64]:
    """Votes for each shift from ``low`` to ``high`` by equal halves (see above)."""
    keys_a, where_a = _halves(a)
    common = np.bincount(keys_a, minlength=_HALF_KEYS)
    keep = common[keys_a] <= _KEY_REPEAT_LIMIT
    keys_a, where_a = keys_a[keep], where_a[keep]
    order = np.argsort(keys_a, kind="stable")
    keys_a, where_a = keys_a[order], where_a[order]
    keys_b, where_b = _halves(b)
    first = np.searchsorted(keys_a, keys_b, "left")
    counts = np.searchsorted(keys_a, keys_b, "right") - first
    total = int(counts.sum())
    if total > _MAX_PAIRS:  # very repetitive sound: a sample of b's halves is enough
        step = -(-total // _MAX_PAIRS)
        keys_b, where_b, first, counts = (
            keys_b[::step],
            where_b[::step],
            first[::step],
            counts[::step],
        )
        total = int(counts.sum())
    within = np.arange(total) - np.repeat(np.cumsum(counts) - counts, counts)
    shifts = np.repeat(where_b, counts) - where_a[np.repeat(first, counts) + within]
    shifts = shifts[(shifts >= low) & (shifts <= high)]
    return np.bincount(shifts - low, minlength=high - low + 1)


# --------------------------------------------------------------------------- files and the library


Progress = Callable[[float], None]


def fingerprint_file(
    path: Path, *, cancelled: ffmpeg.Cancelled | None = None, progress: Progress | None = None
) -> Fingerprint:
    """The fingerprint of the first audio stream of a local file, decoded a second at a time.

    A file without an audio stream, or whose sound is silent throughout, gives the empty
    fingerprint ("no sound"). ``progress`` is called after each second with the share of
    the file done (0 to 1) when its duration is known. Raises ``ReaderError`` as
    ``core.ffmpeg`` does (``unavailable`` without ffmpeg, ``corrupt``, ``timeout`` ...) and
    ``JobCancelled`` when ``cancelled`` says so; ffmpeg is never left running.
    """
    info = ffmpeg.probe(path, cancelled=cancelled)
    if info.audio is None:
        return Fingerprint.empty()
    duration = info.duration
    fingerprinter = Fingerprinter()
    decoded = 0
    blocks = ffmpeg.audio(
        path,
        rate=SAMPLE_RATE,
        timeout=ffmpeg.decode_timeout(duration),
        cancelled=cancelled,
    )
    try:
        for block in blocks:
            fingerprinter.feed(block)
            decoded += len(block) // 2
            if progress is not None and duration:
                progress(min(1.0, decoded / SAMPLE_RATE / duration))
    finally:
        close = getattr(blocks, "close", None)
        if close is not None:
            close()
    found = fingerprinter.finish()
    return found if found.has_sound else Fingerprint.empty()


@dataclass(slots=True)
class AudioFingerprintSummary(FeatureSummary):
    """A :class:`FeatureSummary` with what was found to have no sound, and what had to wait.

    ``no_sound``: files stored as "no sound" (no audio stream, or silent throughout).
    ``unavailable``: files left without a fingerprint because ffmpeg cannot be used; nothing
    is stored for them, so they are done once it can. ``problem`` says why, for people.
    """

    no_sound: int = 0
    unavailable: int = 0
    problem: str | None = None


def ensure_audio_fingerprints(
    db: Database,
    job: JobContext,
    *,
    media_types: Sequence[MediaType] = (MediaType.VIDEO,),
    workers: int = 0,
) -> AudioFingerprintSummary:
    """Fingerprint the sound of present files of ``media_types`` that lack a current one.

    Videos for now; phase 7 passes ``MediaType.AUDIO`` for music and voice notes. Errors
    follow :func:`hashing.store.ensure_features`: a corrupt file, or one that took too long
    to decode, is stored as an error until it changes; a locked or changed file is tried
    again next time. Without ffmpeg nothing is read or stored and the files are counted as
    ``unavailable``. Progress inside a long file is reported in bytes (the file's size in
    proportion to the time decoded). A cancelled job keeps what was finished.
    """
    features = FeaturesRepo(db)
    kinds = list(media_types)

    def lacking() -> Iterator[FileRecord]:
        return features.iter_lacking(FEATURE_AFP, AUDIO_FP_VERSION, kinds)

    if not ffmpeg.available():
        waiting = sum(1 for _ in lacking())
        return AudioFingerprintSummary(unavailable=waiting, problem=ffmpeg.tools().problem)
    total = size = 0
    for record in lacking():
        total, size = total + 1, size + record.signature.size
    silent = _Tally()

    def compute(record: FileRecord) -> Mapping[str, bytes]:
        reported = 0

        def advance(share: float) -> None:
            nonlocal reported
            now = int(share * record.signature.size)
            stage.advance(0, bytes=now - reported)
            reported = now

        try:
            found = fingerprint_file(record.path, cancelled=lambda: job.cancelled, progress=advance)
        finally:
            advance(1.0)
        if not found.has_sound:
            silent.add()
            return {FEATURE_AFP: NO_SOUND}
        return {FEATURE_AFP: found.to_bytes()}

    with job.stage(STAGE_AUDIO, total, size) as stage:
        summary = ensure_features(
            db,
            lacking(),
            compute,
            VERSIONS,
            job=job,
            stage=stage,
            workers=workers,
            hdd_workers=0,  # a song takes about a second to decode and a moment to read
        )
    return AudioFingerprintSummary(
        computed=summary.computed,
        changed=summary.changed,
        issue_count=summary.issue_count,
        issues=summary.issues,
        no_sound=silent.count,
    )


class _Tally:
    """A count that worker threads add to."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.count = 0

    def add(self) -> None:
        with self._lock:
            self.count += 1


def load_fingerprints(db: Database, file_ids: Iterable[int]) -> dict[int, Fingerprint]:
    """Stored, current fingerprints by file id. Files without one, or with an error, are left out.

    "No sound" fingerprints are included: check :attr:`Fingerprint.has_sound`.
    """
    found: dict[int, Fingerprint] = {}
    values = FeaturesRepo(db).get_many(file_ids, FEATURE_AFP, AUDIO_FP_VERSION)
    for file_id, value in values.items():
        try:
            found[file_id] = Fingerprint.from_bytes(value)
        except ValueError as exc:  # written by this version, so only a damaged database
            log.warning("unreadable audio fingerprint of file %d: %s", file_id, exc)
    return found
