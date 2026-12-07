"""The scene video generator: deterministic, changing over time, independent of the frame rate."""

from __future__ import annotations

import numpy as np

from tests.media.video import scene_frames


def _mean_difference(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def test_scene_frames_are_deterministic_and_cut_every_second() -> None:
    frames = scene_frames(4, duration=3.0, fps=10)
    again = scene_frames(4, duration=3.0, fps=10)
    assert len(frames) == 30 and frames[0].shape == (120, 160, 3)
    assert all(np.array_equal(a, b) for a, b in zip(frames, again, strict=True))
    within = _mean_difference(frames[3], frames[4])  # the view moves a little
    across = _mean_difference(frames[9], frames[10])  # a cut at 1 s
    assert 0 < within < 5 < across


def test_the_content_at_a_moment_does_not_depend_on_the_frame_rate() -> None:
    slow = scene_frames(4, duration=1.0, fps=10)
    fast = scene_frames(4, duration=1.0, fps=30)
    assert all(np.array_equal(slow[n], fast[3 * n]) for n in range(10))
    assert not np.array_equal(scene_frames(5, duration=0.1, fps=10)[0], slow[0])


def test_black_intro_and_fade() -> None:
    frames = scene_frames(4, duration=2.0, fps=10, black_intro=0.5, fade=0.5)
    assert all(frame.max() == 0 for frame in frames[:5])
    assert 0 < frames[7].mean() < frames[12].mean()
