"""Hearing where the sound of a file ends, on generated samples: no files, no ffmpeg."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from mediasift.hashing.sound_quality import (
    BAND_HZ,
    BANDS,
    NO_SIDE,
    RATE,
    SoundProfile,
    lacks_top,
    measure,
)
from tests.media.audio import Samples, lowpassed, noise, recording, silence


def pcm(samples: Samples, gain: float = 1.0) -> np.ndarray[tuple[int, int], np.dtype[np.int16]]:
    """16-bit samples in two columns, cut off at the top as a file would be."""
    table = samples if samples.ndim == 2 else np.stack([samples, samples], axis=1)
    return (np.clip(table * gain, -1, 1) * 32767).astype(np.int16)


@pytest.fixture(scope="module")
def song() -> Samples:
    return recording(1, 5.0, air=-25)


def test_a_recording_with_sound_to_the_top_has_no_wall(song: Samples) -> None:
    found = measure(pcm(song))
    assert found.wall is None and found.is_stereo and not found.clipped


@pytest.mark.parametrize("top", [5_500, 11_000, 15_000, 16_000, 18_500, 20_000])
def test_a_cut_is_found_where_it_is_and_the_original_shows_what_is_missing(
    song: Samples, top: int
) -> None:
    whole, cut = measure(pcm(song)), measure(pcm(lowpassed(song, top)))
    assert cut.wall is not None and abs(cut.wall - top) < 500
    assert lacks_top(cut, whole) and not lacks_top(whole, cut)
    assert not lacks_top(cut, cut)


def test_only_the_missing_sound_counts_not_the_loudness(song: Samples) -> None:
    whole, cut = measure(pcm(song, 0.1)), measure(pcm(lowpassed(song, 15_000)))
    assert lacks_top(cut, whole)
    assert not lacks_top(measure(pcm(lowpassed(song, 15_000), 0.1)), cut)


def test_clipping_and_noise_do_not_pass_for_high_sounds() -> None:
    """Both put something above the cut of an honest file; it is not the rest of the music."""
    for seed, air in ((2, -40.0), (3, -30.0), (4, -20.0)):
        mastered = lowpassed(recording(seed, 5.0, air=air), 16_000)
        source = measure(pcm(mastered))
        louder = measure(pcm(mastered, 4.0))
        assert louder.clipped and not lacks_top(source, louder)
        for level in (0.0003, 0.001, 0.003, 0.006, 0.01, 0.02, 0.05, 0.1):
            hiss = level * noise(seed, 5.0, RATE)[:, None]
            assert not lacks_top(source, measure(pcm(mastered + hiss))), (air, level)


def test_steady_high_sounds_are_told_from_noise_by_what_is_under_the_cut() -> None:
    """The case of a cut that is no sharp edge: the file is already weaker before it."""
    fading = [-20] * 45 + [-23] * 5 + [-98] * (BANDS - 50)
    file = SoundProfile(tuple(fading), round(50 * BAND_HZ))
    steady = SoundProfile((-20,) * BANDS)
    assert lacks_top(file, steady)
    noisy = SoundProfile(tuple([-20] * 45 + [-20] * 5 + [-23] * (BANDS - 50)))
    assert not lacks_top(file, noisy)
    assert lacks_top(file, replace(noisy, moves=(50,) * BANDS))


def test_a_sound_that_fades_or_only_sometimes_stops_has_no_wall(song: Samples) -> None:
    dark = measure(pcm(recording(5, 5.0, air=-90)))
    half = song.copy()
    half[: len(half) // 2] = lowpassed(song, 12_000)[: len(half) // 2]
    assert dark.wall is None and measure(pcm(half)).wall is None
    # Two seconds are too little to call anything steady.
    assert measure(pcm(lowpassed(song, 15_000)[: 2 * RATE])).wall is None


def test_channels(song: Samples) -> None:
    middle = song.mean(axis=1)
    alone = measure(pcm(middle))
    assert alone.side == NO_SIDE and alone.is_mono and not alone.is_stereo
    # An old record played in stereo: the needle's noise differs, the music does not.
    rough = np.stack([middle, middle], axis=1) + 0.02 * np.stack(
        [noise(1, 5.0, RATE), noise(2, 5.0, RATE)], axis=1
    )
    worn = measure(pcm(rough))
    assert not worn.is_stereo


def test_silence_and_next_to_no_sound_say_nothing(song: Samples) -> None:
    whole = measure(pcm(song))
    for samples in (silence(3.0, RATE), song[:100], song[:0]):
        found = measure(pcm(samples))
        assert found.wall is None and len(found.levels) == BANDS
        assert not lacks_top(found, whole) and not lacks_top(whole, found)


def test_a_low_sample_rate_is_a_wall_whatever_resampling_left_above_it(song: Samples) -> None:
    whole = measure(pcm(song))
    low = measure(pcm(song), 32_000)
    assert low.wall is not None and 15_500 < low.wall <= 16_000
    assert lacks_top(low, whole) and not lacks_top(whole, low)
    # What is left above 11 kHz in a file at 22 kHz is no proof against another one.
    reduced = pcm(lowpassed(song, 11_000))
    assert not lacks_top(measure(reduced), measure(pcm(song), 22_050))


def test_a_profile_survives_storing_and_damage_is_unknown(song: Samples) -> None:
    for profile in (measure(pcm(song)), measure(pcm(lowpassed(song, 15_000), 4.0))):
        assert SoundProfile.from_bytes(profile.to_bytes()) == profile
        assert SoundProfile.from_bytes(profile.to_bytes()[:-1]) is None
    assert SoundProfile.from_bytes(None) is None
