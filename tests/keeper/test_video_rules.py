"""The video keeper rules and engines on synthetic candidates: no files, no ffmpeg."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper import (
    BitrateRule,
    ColourRule,
    DurationRule,
    FrameRateRule,
    LargerPictureRule,
    MoreBitsRule,
    SoundTrackRule,
    VideoFactsRule,
    VideoLengthRule,
    VideoResolutionRule,
    bitrate_text,
    default_engine,
)
from mediasift.keeper.engine import Candidate, GroupRule
from mediasift.keeper.video_rules import (
    DETAIL_SCALES,
    FEATURE_DETAIL,
    encode_detail,
    needs_a_look,
)
from tests.keeper.helpers import ROOT, cand

MBIT = 1_000_000
HD, FHD, UHD = (1280, 720), (1920, 1080), (3840, 2160)
TAKEN = datetime(2021, 5, 1, 12, tzinfo=UTC)
CAMERA: dict[str, Any] = {
    "taken_at": TAKEN,
    "camera_make": "Maker",
    "gps_lat": 30.0,
    "gps_lon": 31.0,
}
"""The facts a phone writes and a chat app strips."""

RULES: tuple[GroupRule, ...] = (
    SoundTrackRule(),
    VideoResolutionRule(),
    FrameRateRule(),
    ColourRule(),
    BitrateRule(),
    VideoFactsRule(),
    VideoLengthRule(),
    LargerPictureRule(),
    MoreBitsRule(),
    DurationRule(),
)


def video(
    file_id: int,
    *,
    size: tuple[int, int] | None = FHD,
    bitrate: float | None = 8 * MBIT,
    seconds: float | None = 10.0,
    rel: str = "",
    codec: str = "h264",
    fps: float | None = 30.0,
    vfr: bool = False,
    audio: bool = True,
    detail: float | None = None,
    extra: dict[str, Any] | None = None,
    **facts: Any,
) -> Candidate:
    """A video candidate whose metadata says what is given (None: unknown).

    ``detail`` is the share of what is seen at every scale, as ``ensure_detail_features`` stores.
    """
    width, height = size if size is not None else (None, None)
    known: dict[str, Any] = {"fps": fps, "vfr": vfr, "has_audio": audio, "bit_depth": 8}
    meta = MediaMetadata(
        width=width,
        height=height,
        codec=codec,
        bitrate=None if bitrate is None else round(bitrate),
        duration_ms=None if seconds is None else round(seconds * 1000),
        extra=known | (extra or {}),
        **facts,
    )
    features = {}
    if detail is not None:
        features[FEATURE_DETAIL] = encode_detail([detail] * len(DETAIL_SCALES))
    return cand(
        file_id,
        rel or f"video{file_id}.mp4",
        meta=meta,
        media=MediaType.VIDEO,
        features=features,
    )


def keeper(kind: MatchKind, *candidates: Candidate) -> tuple[int, str]:
    chosen = default_engine(kind).choose(candidates)
    return chosen.keeper_id, chosen.reason


def best(*candidates: Candidate) -> int:
    """The keeper, which must not depend on the order of the ids."""
    kind = MatchKind.SIMILAR_VIDEO
    found, _ = keeper(kind, *candidates)
    turned = {c.id: len(candidates) + 1 - c.id for c in candidates}
    again, _ = keeper(
        kind,
        *(
            dataclasses.replace(c, record=dataclasses.replace(c.record, id=turned[c.id]))
            for c in candidates
        ),
    )
    assert turned[found] == again, "the files are told apart only by their ids"
    return found


# --------------------------------------------------------------------------- bit rates and codecs


def test_at_one_size_the_higher_bit_rate_wins_over_length() -> None:
    rich = video(2, bitrate=12 * MBIT, seconds=10.0)
    long = video(1, bitrate=3 * MBIT, seconds=10.5)
    assert keeper(MatchKind.SIMILAR_VIDEO, long, rich) == (2, "kept: higher bit rate (12.0 Mbit/s)")


@pytest.mark.parametrize("copy_rate", [2, 8, 10, 12, 15])
def test_a_phones_hevc_original_beats_its_h264_copy_at_a_higher_rate(copy_rate: float) -> None:
    original = video(1, codec="hevc", bitrate=8 * MBIT, rel="Downloads/a copy.mp4", **CAMERA)
    export = video(2, bitrate=copy_rate * MBIT, rel="DCIM/Camera/IMG_0001.mp4", taken_at=TAKEN)
    assert best(original, export) == 1


@pytest.mark.parametrize("copy_rate", [6, 8, 10, 12])
def test_hevc_beats_h264_at_a_somewhat_higher_rate_without_any_facts(copy_rate: float) -> None:
    original = video(1, codec="hevc", bitrate=8 * MBIT, rel="Downloads/a copy.mp4")
    export = video(2, bitrate=copy_rate * MBIT, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(original, export) == 1


@pytest.mark.parametrize("copy_rate", [2, 4, 7, 9])
@pytest.mark.parametrize("codec", ["hevc", "vp9"])
def test_an_h264_original_beats_its_squeezed_copy_in_a_newer_codec(
    copy_rate: float, codec: str
) -> None:
    """Even without any fact that tells them apart."""
    original = video(1, bitrate=17 * MBIT, rel="Downloads/a copy.mp4")
    squeezed = video(2, codec=codec, bitrate=copy_rate * MBIT, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(original, squeezed) == 1


def test_an_old_codec_needs_far_more_bits() -> None:
    old = video(1, codec="mpeg2video", bitrate=9 * MBIT)
    new = video(2, bitrate=7 * MBIT)
    assert best(old, new) == 2
    reason = keeper(MatchKind.SIMILAR_VIDEO, old, new)[1]
    assert reason == "kept: better picture quality (H.264, 7.0 Mbit/s)"


def test_a_file_with_the_camera_and_place_is_the_source_of_one_without() -> None:
    """Saving a video again with more bits does not make it better, up to twice as many."""
    original = video(1, bitrate=8 * MBIT, **CAMERA)
    assert best(original, video(2, bitrate=14 * MBIT, taken_at=TAKEN)) == 1
    assert best(original, video(2, bitrate=20 * MBIT, taken_at=TAKEN)) == 2


def test_a_remux_is_not_told_apart_by_its_bit_rate() -> None:
    mp4 = video(1, bitrate=8_000_000)
    mkv = video(2, bitrate=8_040_000)
    for rule in (BitrateRule(), MoreBitsRule()):
        scores = rule.score_group([mp4, mkv])
        assert scores[0].value == scores[1].value


def test_the_pictures_own_rate_counts_when_every_file_states_it() -> None:
    """A copy with uncompressed sound has the higher rate of the two, but not the better picture."""
    original = video(1, bitrate=3.1 * MBIT, extra={"video_bitrate": 3_000_000})
    copy = video(2, bitrate=3.7 * MBIT, extra={"video_bitrate": 2_200_000})
    assert best(original, copy) == 1
    unstated = video(3, bitrate=3.12 * MBIT)
    scores = BitrateRule().score_group([original, unstated])
    assert scores[0].value == scores[1].value


# --------------------------------------------------------------------------- size


def test_a_larger_picture_beats_length_and_the_smaller_copy() -> None:
    original = video(2, size=FHD, bitrate=8 * MBIT, seconds=10.0)
    small = video(1, size=HD, bitrate=3 * MBIT, seconds=10.4)
    found = keeper(MatchKind.SIMILAR_VIDEO, small, original)
    assert found == (2, "kept: higher resolution (1920×1080), higher bit rate (8.0 Mbit/s)")


@pytest.mark.parametrize(
    ("source", "rate", "size", "copy_rate"),
    [(HD, 12, FHD, 12), (HD, 12, UHD, 6), (HD, 5, FHD, 5), (FHD, 17, UHD, 17), (FHD, 17, UHD, 8)],
)
def test_an_enlarged_copy_with_no_more_bits_loses(
    source: tuple[int, int], rate: float, size: tuple[int, int], copy_rate: float
) -> None:
    original = video(1, size=source, bitrate=rate * MBIT, rel="Downloads/a copy.mp4")
    enlarged = video(2, size=size, bitrate=copy_rate * MBIT, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(original, enlarged) == 1
    reason = keeper(MatchKind.SIMILAR_VIDEO, original, enlarged)[1]
    shown = f"{source[0]}×{source[1]}"
    assert reason.startswith(f"kept: real detail at {shown}: the larger copy shows no more")


def test_a_small_copy_with_more_bits_than_it_can_use_does_not_beat_the_larger_original() -> None:
    original = video(1, size=UHD, bitrate=45 * MBIT, rel="Downloads/a copy.mp4")
    for_editing = video(2, size=FHD, bitrate=60 * MBIT, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(original, for_editing) == 1


def test_an_enlarged_copy_still_beats_a_small_one() -> None:
    original = video(1, size=HD, bitrate=12 * MBIT)
    enlarged = video(2, size=UHD, bitrate=9 * MBIT)
    chat = video(3, size=(640, 360), bitrate=1 * MBIT)
    ranking = default_engine(MatchKind.SIMILAR_VIDEO).rank([chat, enlarged, original])
    assert [r.file_id for r in ranking] == [1, 2, 3]


@pytest.mark.parametrize("original_rate", [0.3, 0.7, 1.2])
def test_a_still_original_does_not_lose_to_a_smaller_copy_with_more_bits(
    original_rate: float,
) -> None:
    """A recorded screen needs hardly any bits; the encoder of a chat app spends more."""
    original = video(1, bitrate=original_rate * MBIT, rel="Downloads/a copy.mp4")
    chat = video(2, size=HD, bitrate=1.5 * MBIT, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(original, chat) == 1


def test_a_date_or_a_camera_speaks_for_a_large_file_with_few_bits() -> None:
    original = video(1, bitrate=2 * MBIT, taken_at=TAKEN)
    export = video(2, size=HD, bitrate=6 * MBIT)
    assert best(original, export) == 1
    seen = video(1, bitrate=2 * MBIT, detail=0.4, **CAMERA)
    assert best(seen, export) == 1


def test_what_was_seen_in_the_frames_decides_what_the_metadata_cannot() -> None:
    small = video(1, size=HD, bitrate=2.2 * MBIT)
    for detail, wins in ((0.4, 1), (0.75, 2), (0.55, 2)):
        large = video(2, bitrate=1.5 * MBIT, detail=detail)
        assert best(small, large) == wins, detail
    # Real detail also saves a stripped original from a smaller copy that kept its tags.
    tagged = video(1, size=HD, bitrate=5 * MBIT, **CAMERA)
    assert best(tagged, video(2, bitrate=4 * MBIT)) == 1
    assert best(tagged, video(2, bitrate=4 * MBIT, detail=0.75)) == 2


def test_only_large_files_with_few_bits_need_a_look() -> None:
    small = video(1, size=HD, bitrate=2.2 * MBIT)
    starved = video(2, bitrate=1.5 * MBIT)
    assert [c.id for c in needs_a_look([small, starved])] == [2]
    assert needs_a_look([small, video(2, bitrate=8 * MBIT)]) == []
    assert needs_a_look([small, video(2, bitrate=1.5 * MBIT, detail=0.4)]) == []
    assert needs_a_look([small, video(2, bitrate=1.5 * MBIT, **CAMERA)]) == []
    assert needs_a_look([small, video(2, size=HD, bitrate=1 * MBIT)]) == []


@pytest.mark.parametrize(
    "size",
    [(2560, 1080), (1920, 1440), (1080, 1920), (1920, 1088)],
    ids=["bars at the sides", "bars above and below", "turned", "padded"],
)
def test_bars_and_turns_are_not_a_larger_picture(size: tuple[int, int]) -> None:
    for rule in (VideoResolutionRule(), LargerPictureRule()):
        scores = rule.score_group([video(1), video(2, size=size)])
        assert scores[0].value == scores[1].value
    assert best(video(1, bitrate=8 * MBIT), video(2, size=size, bitrate=6 * MBIT)) == 1


def test_a_real_crop_of_a_larger_picture_is_still_smaller() -> None:
    wide = video(1, size=UHD, bitrate=40 * MBIT)
    cropped = video(2, size=(1440, 1080), bitrate=10 * MBIT)
    assert best(wide, cropped) == 1


# --------------------------------------------------------------------------- frames, colour, sound


def test_half_the_frames_lose_and_repeated_frames_gain_nothing() -> None:
    fast = video(1, fps=60.0, bitrate=12 * MBIT)
    halved = video(2, fps=30.0, bitrate=8 * MBIT)
    found = keeper(MatchKind.SIMILAR_VIDEO, halved, fast)
    assert found[0] == 1
    assert found[1].startswith("kept: smoother motion (60 frames a second)")
    original = video(1, fps=30.0, bitrate=8 * MBIT, taken_at=TAKEN)
    for rate in (5, 8, 9):
        assert best(original, video(2, fps=60.0, bitrate=rate * MBIT)) == 1


def test_a_varying_frame_rate_is_neither_better_nor_worse() -> None:
    varying = video(1, fps=46.0, vfr=True, bitrate=17 * MBIT)
    sixty = video(2, fps=60.0, bitrate=20 * MBIT)
    thirty = video(3, fps=30.0, bitrate=8 * MBIT)
    first, second, third = FrameRateRule().score_group([varying, sixty, thirty])
    assert first.value == second.value > third.value
    assert first.reason == ""
    assert best(varying, thirty) == 1


def test_hdr_colour_beats_a_copy_for_older_screens() -> None:
    hdr = video(1, codec="hevc", bitrate=8 * MBIT, extra={"hdr": True, "bit_depth": 10})
    sdr = video(2, bitrate=20 * MBIT)
    found = keeper(MatchKind.SIMILAR_VIDEO, hdr, sdr)
    assert found[0] == 1 and found[1].startswith("kept: HDR colour")
    squeezed = video(1, codec="hevc", bitrate=1 * MBIT, extra={"hdr": True, "bit_depth": 10})
    assert best(squeezed, sdr) == 2


def test_ten_bits_count_only_with_the_bits_to_fill_them() -> None:
    plain = video(2, bitrate=17 * MBIT)
    deep = {"bit_depth": 10}
    camera = video(1, codec="hevc", bitrate=50 * MBIT, extra=deep)
    assert keeper(MatchKind.SIMILAR_VIDEO, camera, plain)[1].startswith("kept: 10-bit colour")
    # A converter writes 10-bit HEVC from anything.
    assert best(video(1, codec="hevc", bitrate=8 * MBIT, extra=deep), plain) == 2


def test_a_silent_copy_never_beats_one_with_sound() -> None:
    original = video(1, bitrate=8 * MBIT, rel="Downloads/a copy.mp4")
    for better in (
        {"bitrate": 8 * MBIT},
        {"bitrate": 30 * MBIT},
        {"size": UHD, "bitrate": 60 * MBIT, "taken_at": TAKEN},
        {"fps": 60.0, "bitrate": 30 * MBIT, "seconds": 11.0},
    ):
        silent = video(2, audio=False, rel="DCIM/Camera/IMG_0001.mp4", **better)
        assert best(original, silent) == 1
    reason = keeper(MatchKind.SIMILAR_VIDEO, original, video(2, audio=False))[1]
    assert reason.startswith("kept: has sound")


def test_a_silent_recording_beats_its_small_copy_with_music() -> None:
    drone = video(1, size=UHD, bitrate=60 * MBIT, audio=False, **CAMERA)
    assert best(drone, video(2, size=HD, bitrate=3 * MBIT)) == 1
    # Not when the copy with sound is as good a picture, or a camera's own as well.
    assert best(drone, video(2, size=UHD, bitrate=50 * MBIT)) == 2
    assert best(drone, video(2, size=HD, bitrate=3 * MBIT, **CAMERA)) == 2


# --------------------------------------------------------------------------- facts and length


def test_the_file_with_the_cameras_facts_is_the_original() -> None:
    original = video(1, rel="Downloads/a copy.mp4", **CAMERA)
    stripped = video(2, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(original, stripped) == 1
    reason = keeper(MatchKind.SIMILAR_VIDEO, original, stripped)[1]
    assert reason.startswith("kept: more complete metadata (date, camera, location)")


def test_the_day_of_the_conversion_is_not_the_day_it_was_taken() -> None:
    def facts(*group: Candidate) -> list[float]:
        return [score.value for score in VideoFactsRule().score_group(group)]

    dated = video(1, taken_at=TAKEN)
    zone = video(2, taken_at=TAKEN.replace(hour=20))
    later = video(3, taken_at=TAKEN.replace(year=2023))
    assert facts(dated, zone, later) == [1.0, 1.0, 0.0]
    bare = video(4)
    marked = video(5, taken_at=TAKEN, extra={"encoder": "HandBrake 1.7.2 2024010100"})
    assert facts(bare, marked) == [0.0, 0.0]
    assert facts(dated, marked) == [1.0, 1.0]


def test_the_camera_counts_for_more_than_a_date() -> None:
    old_camera = video(1, codec="mjpeg", size=(640, 480), bitrate=14 * MBIT)
    copy = video(2, size=(640, 480), bitrate=3 * MBIT, taken_at=TAKEN)
    assert best(old_camera, copy) == 1
    named = video(1, camera_make="Maker")
    dated = video(2, taken_at=TAKEN)
    first, second = VideoFactsRule().score_group([named, dated])
    assert first.value > second.value


def test_a_few_frames_more_is_the_original() -> None:
    trimmed = video(1, seconds=9.9)
    whole = video(2, seconds=10.0)
    assert keeper(MatchKind.SIMILAR_VIDEO, trimmed, whole) == (2, "kept: longer (10.0 s)")


def test_a_cut_copy_loses_even_when_the_rest_needs_more_bits() -> None:
    whole = video(1, bitrate=8 * MBIT, seconds=10.0, rel="Downloads/a copy.mp4")
    cut = video(2, bitrate=9 * MBIT, seconds=9.2, rel="DCIM/Camera/IMG_0001.mp4")
    assert best(whole, cut) == 1


# --------------------------------------------------------------------------- the engine as a whole


def test_quality_comes_before_folders_and_names() -> None:
    bad = "WhatsApp Video/Downloads/clip - Copy (1).mp4"
    good = "DCIM/Camera/VID_20210101_120000.mp4"
    copies = (
        {"bitrate": 5 * MBIT},
        {"size": HD, "bitrate": 5 * MBIT},
        {"fps": 30.0, "bitrate": 7 * MBIT},
        {"audio": False},
        {"seconds": 9.0},
        {"taken_at": None},
    )
    for changed in copies:
        facts: dict[str, Any] = {"fps": 60.0, "taken_at": TAKEN}
        original = video(1, rel=bad, **facts)
        assert best(original, video(2, rel=good, **(facts | changed))) == 1, changed


def test_equal_files_are_told_apart_by_their_folders() -> None:
    assert best(video(1, rel="Downloads/a.mp4"), video(2, rel="DCIM/a.mp4")) == 2


def test_unknown_values_and_pictures_are_neutral() -> None:
    unread = video(1, size=None, bitrate=None, seconds=None, fps=None)
    picture = cand(2, "photo.jpg", meta=MediaMetadata(width=4000, height=3000))
    never = cand(3, "never.mp4", media=MediaType.VIDEO)
    for rule in RULES:
        if isinstance(rule, SoundTrackRule):
            continue
        scores = rule.score_group([unread, picture, never])
        assert len({score.value for score in scores}) == 1, rule.name
        assert {score.reason for score in scores} == {""}, rule.name


def test_metadata_read_by_an_earlier_version_still_ranks() -> None:
    """Without the picture's own rate, colour or encoder: a drive that is not connected."""

    def old(file_id: int, rate: float) -> Candidate:
        meta = MediaMetadata(1920, 1080, codec="h264", bitrate=round(rate), duration_ms=10_000)
        return cand(file_id, f"{file_id}.mp4", meta=meta, media=MediaType.VIDEO)

    assert best(old(1, 8 * MBIT), old(2, 3 * MBIT)) == 1
    mixed = video(2, bitrate=8.1 * MBIT, extra={"video_bitrate": 7_900_000})
    scores = BitrateRule().score_group([old(1, 8 * MBIT), mixed])
    assert scores[0].value == scores[1].value


def test_a_clip_group_keeps_the_longest_video_whatever_its_quality() -> None:
    long = video(1, size=(640, 360), bitrate=1 * MBIT, seconds=60.0, audio=False)
    clip = video(2, size=(1920, 1080), bitrate=20 * MBIT, seconds=12.0, **CAMERA)
    found, reason = keeper(MatchKind.VIDEO_CLIP, clip, long)
    assert found == 1 and reason.startswith("kept: longer (60.0 s)")


def test_a_read_only_copy_is_kept_first_in_a_video_group() -> None:
    frozen = dataclasses.replace(ROOT, id=2, path=Path("/archive"), read_only=True)
    small = cand(
        1,
        "small.mp4",
        root=frozen,
        meta=MediaMetadata(width=320, height=240, bitrate=MBIT, duration_ms=10_000),
        media=MediaType.VIDEO,
    )
    assert keeper(MatchKind.SIMILAR_VIDEO, small, video(2))[0] == 1


@pytest.mark.parametrize(
    ("bits", "text"),
    [(640_000, "640 kbit/s"), (999_499, "999 kbit/s"), (2_400_000, "2.4 Mbit/s")],
)
def test_bitrate_text(bits: int, text: str) -> None:
    assert bitrate_text(bits) == text
