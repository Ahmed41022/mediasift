"""Audio fingerprints on PCM generated in NumPy: the scheme, comparing, packing and speed."""

from __future__ import annotations

import time
from itertools import combinations

import numpy as np
import pytest
from numpy.typing import NDArray

from mediasift.hashing.audio_fp import (
    AUDIO_FP_VERSION,
    HOP_SECONDS,
    NO_SOUND,
    SAME_BER,
    SAMPLE_RATE,
    AudioMatch,
    Fingerprint,
    Fingerprinter,
    compare,
    compute_fingerprint,
    same_sound,
    sound_within,
)
from tests.media.audio import melody, noise, silence, song

R = SAMPLE_RATE


def pcm(samples: NDArray[np.float32]) -> NDArray[np.int16]:
    return (np.clip(samples, -1, 1) * 32767).astype(np.int16)


def fp(samples: NDArray[np.float32]) -> Fingerprint:
    return compute_fingerprint(pcm(samples), R)


def lead(samples: NDArray[np.float32], seconds: float) -> NDArray[np.float32]:
    """The same sound starting ``seconds`` later."""
    return np.concatenate([silence(seconds, R), samples])


def found(match: AudioMatch | None) -> AudioMatch:
    assert match is not None
    return match


# --------------------------------------------------------------------------- the fingerprint


def test_deterministic_and_streamed_in_any_pieces() -> None:
    samples = pcm(song(1, 5.0, R))
    whole = compute_fingerprint(samples, R)
    assert len(whole) == (samples.size - 2048) // 256  # one per pair of frames
    assert whole.values.dtype == np.uint32 and whole.has_sound
    again = compute_fingerprint(samples.copy(), R)
    assert np.array_equal(whole.values, again.values)
    assert np.array_equal(whole.silent, again.silent)

    # As ffmpeg gives it, a second of bytes at a time, or in odd pieces: the same fingerprint.
    seconds = [samples[i : i + R].astype("<i2").tobytes() for i in range(0, samples.size, R)]
    cuts = np.cumsum(np.random.Generator(np.random.PCG64(3)).integers(1, 3000, 40))
    for pieces in (seconds, np.split(samples, cuts)):
        streamed = Fingerprinter()
        for piece in pieces:
            streamed.feed(piece)
        result = streamed.finish()
        assert np.array_equal(result.values, whole.values)
        assert np.array_equal(result.silent, whole.silent)

    assert np.allclose(whole.times[:3], [0.0, HOP_SECONDS, 2 * HOP_SECONDS])
    assert whole.duration == pytest.approx(len(whole) * HOP_SECONDS)


def test_input_is_checked() -> None:
    with pytest.raises(ValueError, match="5512"):
        compute_fingerprint(pcm(song(1, 1.0, 22050)), 22050)
    with pytest.raises(ValueError, match="int16"):
        compute_fingerprint(song(1, 1.0, R), R)  # type: ignore[arg-type]
    assert len(compute_fingerprint(b"", R)) == 0
    assert len(compute_fingerprint(pcm(song(1, 0.3, R)), R)) == 0  # shorter than a frame


def test_packing_round_trip_and_refusals() -> None:
    original = fp(add_quiet_gap(song(2, 4.0, R)))
    data = original.to_bytes()
    assert data[:4] == b"AFP" + bytes([AUDIO_FP_VERSION])
    back = Fingerprint.from_bytes(data)
    assert np.array_equal(back.values, original.values)
    assert np.array_equal(back.silent, original.silent)
    assert back.silent.any() and not back.silent.all()

    empty = Fingerprint.from_bytes(NO_SOUND)
    assert len(empty) == 0 and not empty.has_sound
    for bad in (b"", b"AF", b"XYZ" + data[3:], data[:3] + b"\x09" + data[4:], data[:-1]):
        with pytest.raises(ValueError):
            Fingerprint.from_bytes(bad)
    with pytest.raises(ValueError):
        Fingerprint(np.zeros(3, np.uint32), np.zeros(2, np.bool_))


def add_quiet_gap(samples: NDArray[np.float32]) -> NDArray[np.float32]:
    """One second of silence in the middle."""
    half = samples.size // 2
    return np.concatenate([samples[:half], silence(1.0, R), samples[half:]])


def test_silence_is_flagged_and_never_matched() -> None:
    tune = song(3, 4.0, R)
    gapped = fp(np.concatenate([silence(1.0, R), tune, silence(1.0, R)]))
    flagged = np.flatnonzero(gapped.silent) * HOP_SECONDS
    # Silent from the start until the first frame holding the tune, and again at the end.
    assert gapped.silent[: int(0.6 / HOP_SECONDS)].all()
    assert not gapped.silent[int(1.1 / HOP_SECONDS) : int(4.6 / HOP_SECONDS)].any()
    assert gapped.silent[-int(0.6 / HOP_SECONDS) :].all(), flagged

    hiss = noise(1, 4.0, R) * 10 ** (-70 / 20)  # far below speech: a quiet room
    for quiet in (silence(4.0, R), hiss):
        nothing = fp(quiet)
        assert len(nothing) > 0 and nothing.silent.all() and not nothing.has_sound
        assert compare(nothing, nothing, max_offset=None) is None
        assert compare(fp(tune), nothing, max_offset=None) is None
        assert not same_sound(compare(nothing, fp(tune), max_offset=None))
    assert compare(Fingerprint.empty(), fp(tune), max_offset=None) is None

    # Silent stretches are no evidence either way: the tune with and without gaps matches.
    match = found(compare(fp(tune), gapped, max_offset=None))
    assert match.ber < 0.15 and abs(match.offset - 1.0) <= HOP_SECONDS
    assert match.compared < match.overlap + 1e-9


# --------------------------------------------------------------------------- comparing


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_volume_down_6_db_matches(seed: int) -> None:
    tune = song(seed, 4.0, R)
    match = found(compare(fp(tune), fp(tune * 0.5), max_offset=None))
    assert match.ber < 0.02 and match.offset == 0.0
    assert same_sound(match)


@pytest.mark.parametrize("delay", [0.4, 1.0, 0.07])
def test_a_later_copy_is_found_within_one_hop(delay: float) -> None:
    tune = song(4, 5.0, R)
    match = found(compare(fp(tune), fp(lead(tune, delay)), max_offset=None))
    assert abs(match.offset - delay) <= HOP_SECONDS, match
    assert match.ber < 0.15 and same_sound(match), match
    # The other way round the offset changes sign.
    back = found(compare(fp(lead(tune, delay)), fp(tune), max_offset=None))
    assert abs(back.offset + delay) <= HOP_SECONDS, back
    # Searching close to zero finds it too, but not when the window is too small.
    near = found(compare(fp(tune), fp(lead(tune, delay)), max_offset=delay))
    assert abs(near.offset - delay) <= HOP_SECONDS
    if delay >= 0.4:
        narrow = compare(fp(tune), fp(lead(tune, delay)), max_offset=0.0)
        assert narrow is None or (narrow.offset == 0.0 and narrow.ber > SAME_BER), narrow


def test_a_trimmed_part_is_found_inside_the_whole() -> None:
    tune = song(5, 8.0, R)
    start = 2.3
    part = tune[int(start * R) : int((start + 3.0) * R)]
    match = found(compare(fp(part), fp(tune), max_offset=None))
    assert abs(match.offset - start) <= 0.2, match
    assert sound_within(match) and not same_sound(match), match
    assert match.coverage_a > 0.95 and match.coverage_b < 0.5
    # From the long side: the offset is negative, and the long one is not inside the part.
    whole = found(compare(fp(tune), fp(part), max_offset=None))
    assert abs(whole.offset + start) <= 0.2 and not sound_within(whole)


def test_max_offset_bounds_the_search() -> None:
    tune = song(6, 8.0, R)
    later = fp(lead(tune, 3.0))
    assert same_sound(compare(fp(tune), later, max_offset=3.1))
    limited = compare(fp(tune), later, max_offset=1.0)
    assert limited is None or (abs(limited.offset) <= 1.0 + HOP_SECONDS and limited.ber > SAME_BER)
    with pytest.raises(ValueError):
        compare(fp(tune), later, max_offset=-1.0)


def test_different_sounds_are_not_matched() -> None:
    """Measured bit error rates of unrelated sounds at the offset that fits them best."""
    sounds = {f"song {s}": fp(song(s, 5.0, R)) for s in range(1, 6)}
    sounds |= {f"melody {s}": fp(melody(s, 5.0, R)) for s in range(1, 6)}
    sounds["noise"] = fp(noise(9, 5.0, R))
    rates: list[tuple[float, str]] = []
    for (x, a), (y, b) in combinations(sounds.items(), 2):
        match = compare(a, b, max_offset=None)
        assert not same_sound(match) and not sound_within(match), (x, y, match)
        if match is not None:
            rates.append((round(match.ber, 3), f"{x} / {y}"))
    rates.sort()
    assert rates[0][0] > SAME_BER + 0.04, f"lowest bit error rates of different sounds: {rates[:8]}"


# --------------------------------------------------------------------------- speed


def test_comparing_two_hours_of_fingerprints_takes_well_under_a_second() -> None:
    rng = np.random.Generator(np.random.PCG64(11))
    count = int(3600 / HOP_SECONDS)
    a = rng.integers(0, 2**32, count, dtype=np.uint32)
    flips = np.packbits(rng.random((count, 32)) < 0.2, axis=1).view(">u4").reshape(-1)
    shift = 517
    b = np.concatenate(
        [rng.integers(0, 2**32, shift, dtype=np.uint32), a ^ flips.astype(np.uint32)]
    )
    first, copy = (
        Fingerprint(a, np.zeros(count, np.bool_)),
        Fingerprint(b, np.zeros(b.size, np.bool_)),
    )
    other = Fingerprint(rng.integers(0, 2**32, count, dtype=np.uint32), np.zeros(count, np.bool_))

    started = time.perf_counter()
    match = found(compare(first, copy, max_offset=None))
    unrelated = compare(first, other, max_offset=None)
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0, f"two comparisons of 1-hour fingerprints took {elapsed:.2f} s"
    assert match.offset == pytest.approx(shift * HOP_SECONDS)
    assert match.ber == pytest.approx(0.2, abs=0.01) and same_sound(match)
    assert unrelated is None or unrelated.ber > 0.45
