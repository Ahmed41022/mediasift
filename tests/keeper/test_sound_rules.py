"""The sound keeper rules and engines on synthetic candidates: no files, no ffmpeg."""

from __future__ import annotations

from typing import Any

import pytest

from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper import (
    MP3_EQUIVALENT,
    LosslessRule,
    SoundQualityRule,
    SoundTagsRule,
    codec_text,
    default_engine,
)
from mediasift.keeper.engine import Candidate
from tests.keeper.helpers import BASE_MTIME_NS, cand

AUDIO, VOICE = MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE
LOSSLESS_CODECS = {"flac", "alac", "wavpack", "ape", "pcm_s16le"}
TAGS = {"artist": "فيروز", "title": "زهرة المدائن", "album": "القدس", "track": "1/9"}


def sound(
    file_id: int,
    codec: str = "mp3",
    kbit: int | None = 128,
    *,
    rate: int | None = 44100,
    channels: int = 2,
    cover: bool = False,
    rel: str = "",
    mtime_ns: int = BASE_MTIME_NS,
    **tags: Any,
) -> Candidate:
    extra: dict[str, Any] = {"lossless": codec in LOSSLESS_CODECS, "has_cover": cover}
    extra |= {"channels": channels} | ({} if rate is None else {"sample_rate": rate})
    bits = None if kbit is None else kbit * 1000
    meta = MediaMetadata(codec=codec, bitrate=bits, extra=extra, **tags)
    name = rel or f"song{file_id}.{codec}"
    return cand(file_id, name, meta=meta, media=MediaType.AUDIO, mtime_ns=mtime_ns)


def keeper(kind: MatchKind, *candidates: Candidate) -> tuple[int, str]:
    chosen = default_engine(kind).choose(candidates)
    return chosen.keeper_id, chosen.reason


def test_lossless_beats_any_lossy_file_with_every_advantage() -> None:
    lossy = sound(1, "mp3", 320, cover=True, rel="Music/song.mp3", mtime_ns=0, **TAGS)
    flac = sound(2, "flac", 700, rel="Downloads/song (1).flac")
    assert keeper(AUDIO, lossy, flac) == (2, "kept: lossless (FLAC), more detail (44.1 kHz)")


def test_opus_at_128_is_not_worse_than_mp3_at_160() -> None:
    opus, mp3 = sound(2, "opus", 128, rate=48000), sound(1, "mp3", 160)
    assert keeper(AUDIO, mp3, opus) == (2, "kept: better sound quality (Opus, 128 kbit/s)")
    assert keeper(AUDIO, opus, sound(3, "mp3", 256))[0] == 3
    assert keeper(AUDIO, sound(4, "aac", 128), sound(5, "wmav1", 128))[0] == 4


def test_the_newer_codecs_are_never_worth_less_than_mp3() -> None:
    assert MP3_EQUIVALENT["mp3"] == 1.0
    assert min(MP3_EQUIVALENT[codec] for codec in ("opus", "aac", "vorbis")) > 1.0
    assert MP3_EQUIVALENT["opus"] == max(MP3_EQUIVALENT.values()) < 2.0


def test_the_higher_bit_rate_comes_before_tags_and_tags_before_folders() -> None:
    rich = sound(1, "mp3", 320, rel="Downloads/song (1).mp3")
    tagged = sound(2, "mp3", 192, rel="Music/a.mp3", cover=True, **TAGS)
    assert keeper(AUDIO, tagged, rich) == (1, "kept: better sound quality (MP3, 320 kbit/s)")
    bare = sound(3, "mp3", 192, rel="Music/b.mp3")
    saved = sound(4, "mp3", 192, rel="Downloads/c (1).mp3", cover=True, **TAGS)
    reason = "kept: more complete tags (artist, title, album, track, cover)"
    assert keeper(AUDIO, bare, saved) == (4, reason)


def test_equal_sound_and_tags_fall_to_the_shared_rules() -> None:
    """Rates this close are one encoder's rounding, not another quality."""
    copy = sound(1, "mp3", 191, rel="Downloads/song.mp3")
    filed = sound(2, "mp3", 192, rel="Music/song.mp3")
    found, reason = keeper(AUDIO, copy, filed)
    assert found == 2 and "not in a folder of copies" in reason


def test_a_telephone_quality_wav_does_not_beat_good_music() -> None:
    phone = sound(1, "pcm_s16le", 128, rate=8000, channels=1)
    assert keeper(AUDIO, phone, sound(2, "mp3", 320)) == (
        2,
        "kept: better sound quality (MP3, 320 kbit/s)",
    )
    assert keeper(AUDIO, phone, sound(3, "amr_nb", 12, rate=8000, channels=1))[0] == 1
    assert LosslessRule().score_group([phone])[0].value == 0


def test_lossless_files_compare_by_what_they_hold_not_how_they_pack() -> None:
    wav = sound(1, "pcm_s16le", 1411)
    flac = sound(2, "flac", 600, **TAGS)
    assert keeper(AUDIO, wav, flac)[0] == 2  # the same samples, and the tags
    reduced = sound(3, "pcm_s16le", 706, rate=22050)
    assert keeper(AUDIO, reduced, flac)[1].startswith("kept: more detail (44.1 kHz)")


def test_what_was_never_read_and_other_media_are_neutral() -> None:
    unread = cand(1, "a.mp3", media=MediaType.AUDIO)
    video = cand(2, "b.mp4", media=MediaType.VIDEO, meta=MediaMetadata(codec="h264", bitrate=9))
    empty = sound(3, "mp3", None, rate=None)
    for rule in (LosslessRule(), SoundQualityRule(), SoundTagsRule()):
        scores = rule.score_group([unread, video, empty])
        assert len({score.value for score in scores}) == 1
        assert {score.reason for score in scores} == {""}


def test_a_voice_note_keeps_its_original_name_then_the_oldest() -> None:
    day = 86_400 * 10**9
    original = sound(3, "opus", 16, rel="PTT-20240102-WA0001.opus", mtime_ns=BASE_MTIME_NS + day)
    converted = sound(1, "pcm_s16le", 1411, rel="mother.wav", cover=True, **TAGS)
    again = sound(2, "opus", 16, rel="PTT-20240102-WA0001 (1).opus")
    assert keeper(VOICE, converted, again, original) == (
        3,
        "kept: name or format of a voice recorder",
    )
    found, reason = keeper(
        VOICE,
        sound(1, "opus", 16, rel="PTT-20240103-WA0009.opus", mtime_ns=BASE_MTIME_NS + day),
        sound(2, "opus", 16, rel="PTT-20240102-WA0001.opus"),
    )
    assert found == 2 and reason.startswith("kept: older file")


def test_every_kind_has_an_engine() -> None:
    files = [sound(1), sound(2)]
    for kind in MatchKind:
        assert default_engine(kind).choose(files).keeper_id in (1, 2)


@pytest.mark.parametrize(
    ("codec", "text"),
    [("mp3", "MP3"), ("opus", "Opus"), ("pcm_s24le", "PCM"), ("wmav2", "WMA"), ("aac", "AAC")],
)
def test_codec_text(codec: str, text: str) -> None:
    assert codec_text(codec) == text
