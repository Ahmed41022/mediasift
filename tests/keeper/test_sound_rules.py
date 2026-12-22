"""The sound keeper rules and engines on synthetic candidates: no files, no ffmpeg."""

from __future__ import annotations

from typing import Any

import pytest

from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.hashing.sound_quality import BAND_HZ, BANDS, FEATURE_SOUND, SoundProfile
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
    heard: SoundProfile | None = None,
    **tags: Any,
) -> Candidate:
    extra: dict[str, Any] = {"lossless": codec in LOSSLESS_CODECS, "has_cover": cover}
    extra |= {"channels": channels} | ({} if rate is None else {"sample_rate": rate})
    bits = None if kbit is None else kbit * 1000
    meta = MediaMetadata(codec=codec, bitrate=bits, extra=extra, **tags)
    name = rel or f"song{file_id}.{codec}"
    features = {} if heard is None else {FEATURE_SOUND: heard.to_bytes()}
    return cand(
        file_id, name, meta=meta, media=MediaType.AUDIO, mtime_ns=mtime_ns, features=features
    )


def heard(wall: int | None = None, side: int = -15) -> SoundProfile:
    """What listening finds in ordinary music that stops at ``wall`` Hz."""
    end = BANDS if wall is None else round(wall / BAND_HZ)
    levels = tuple(round(-10 - band / 2) if band < end else -98 for band in range(BANDS))
    return SoundProfile(levels, wall, side)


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
        "kept: better sound quality (MP3, 320 kbit/s), stereo, unlike another file",
    )
    assert keeper(AUDIO, phone, sound(3, "amr_nb", 12, rate=8000, channels=1))[0] == 1
    assert LosslessRule().score_group([phone, sound(2, "mp3", 320)])[0].value == 0


def test_lossless_files_compare_by_what_they_hold_not_how_they_pack() -> None:
    wav = sound(1, "pcm_s16le", 1411)
    flac = sound(2, "flac", 600, **TAGS)
    assert keeper(AUDIO, wav, flac)[0] == 2  # the same samples, and the tags
    reduced = sound(3, "pcm_s16le", 706, rate=22050)
    assert keeper(AUDIO, reduced, flac)[1].startswith("kept: lossless (FLAC), more detail (44.1")


def test_what_was_never_read_and_other_media_are_neutral() -> None:
    unread = cand(1, "a.mp3", media=MediaType.AUDIO)
    video = cand(2, "b.mp4", media=MediaType.VIDEO, meta=MediaMetadata(codec="h264", bitrate=9))
    empty = sound(3, "mp3", None, rate=None)
    for rule in (LosslessRule(), SoundQualityRule(), SoundTagsRule()):
        scores = rule.score_group([unread, video, empty])
        assert len({score.value for score in scores}) == 1
        assert {score.reason for score in scores} == {""}


def test_a_lossless_file_made_from_a_low_mp3_loses_to_what_shows_it() -> None:
    fake = sound(1, "flac", 700, cover=True, rel="Music/a.flac", heard=heard(15_000), **TAGS)
    true = sound(2, "flac", 900, rel="Downloads/a (1).flac", heard=heard())
    assert keeper(AUDIO, fake, true) == (
        2,
        "kept: lossless (FLAC), has sound above 15 kHz that another file lacks",
    )
    good = sound(3, "mp3", 320, rel="Downloads/a (1).mp3", heard=heard(20_000))
    assert keeper(AUDIO, fake, good) == (
        3,
        "kept: better sound quality (MP3, 320 kbit/s), "
        "has sound above 15 kHz that another file lacks",
    )
    # It is still worth what an MP3 that ends there is, and more than the rest.
    assert keeper(AUDIO, good, true, fake)[0] == 2
    assert keeper(AUDIO, fake, sound(4, "mp3", 64, heard=heard(11_000)))[0] == 1


def test_a_cut_that_every_copy_has_is_not_held_against_the_lossless_file() -> None:
    """A radio recording, or a FLAC made from the MP3 beside it: nothing tells which."""
    flac = sound(1, "flac", 600, rel="Downloads/a (1).flac", heard=heard(15_000))
    mp3 = sound(2, "mp3", 320, cover=True, rel="Music/a.mp3", heard=heard(15_000), **TAGS)
    assert keeper(AUDIO, flac, mp3) == (
        1,
        "kept: lossless (FLAC), though its sound ends at 15 kHz",
    )
    # Opus fills the gap with noise of its own, so it proves nothing.
    opus = sound(3, "opus", 160, heard=heard(20_000))
    assert keeper(AUDIO, flac, opus, mp3)[0] == 1
    # Nor do lossy files at low rates and 8-bit sound: the same high sounds prove nothing there.
    for codec, bit_rate in (("aac", 64), ("vorbis", 64), ("mp3", 80), ("pcm_mulaw", 705)):
        poor = sound(3, codec, bit_rate, heard=heard())
        assert keeper(AUDIO, flac, poor, mp3)[0] == 1, codec
    assert keeper(AUDIO, flac, sound(3, "mp3", 256, heard=heard()), mp3)[0] == 3
    # And a file nobody could listen to is no proof either.
    assert keeper(AUDIO, flac, sound(4, "mp3", 320))[0] == 1


def test_a_high_bit_rate_made_from_a_low_one_counts_for_what_is_left() -> None:
    again = sound(1, "mp3", 320, cover=True, rel="Music/a.mp3", heard=heard(15_000), **TAGS)
    true = sound(2, "mp3", 192, rel="Downloads/a.mp3", heard=heard(18_500))
    found, reason = keeper(AUDIO, again, true)
    assert found == 2 and reason.startswith("kept: better sound quality (MP3, 192 kbit/s), has")
    # Beside only its source nothing shows it, and no more is claimed than the numbers say.
    source = sound(3, "mp3", 96, heard=heard(15_000))
    assert keeper(AUDIO, again, source) == (
        1,
        "kept: better sound quality on paper (MP3, 320 kbit/s), "
        "more complete tags (artist, title, album, track, cover), in Music",
    )
    # An encoder that stops a little early is not a copy of a lesser file.
    early = sound(4, "aac", 192, heard=heard(18_000))
    assert keeper(AUDIO, early, sound(5, "mp3", 192, heard=heard(20_000)))[0] == 4


def test_a_mono_copy_loses_to_stereo_but_a_mono_original_does_not() -> None:
    mono = sound(1, "flac", 500, channels=1, cover=True, heard=heard(side=-60), **TAGS)
    stereo = sound(2, "mp3", 192, heard=heard(18_500))
    assert keeper(AUDIO, mono, stereo) == (
        2,
        "kept: better sound quality (MP3, 192 kbit/s), stereo, unlike another file",
    )
    assert keeper(AUDIO, sound(3, "mp3", 256, channels=1, heard=heard(side=-60)), stereo)[0] == 2
    # The "stereo" copy of a mono recording has the same sound twice.
    doubled = sound(4, "mp3", 320, heard=heard(20_000, side=-60))
    assert keeper(AUDIO, mono, doubled)[0] == 1
    # The same sound twice in a lossless file is still one channel beside real stereo.
    twice = sound(5, "flac", 700, heard=heard(side=-60))
    assert keeper(AUDIO, twice, stereo)[0] == 2


def test_a_low_sample_rate_does_not_win_by_its_bits() -> None:
    low = sound(1, "pcm_s16le", 706, rate=22_050, cover=True, heard=heard(11_000), **TAGS)
    assert keeper(AUDIO, low, sound(2, "mp3", 256, heard=heard(19_500)))[0] == 2
    assert keeper(AUDIO, low, sound(3, "flac", 900, heard=heard()))[0] == 3
    # The original was at that rate: nothing is above it in the MP3 either.
    assert keeper(AUDIO, low, sound(4, "mp3", 320, heard=heard(11_000)))[0] == 1
    dense = sound(5, "mp3", 160, rate=22_050, **TAGS)
    assert keeper(AUDIO, dense, sound(6, "mp3", 128))[0] == 6


def test_only_tags_that_say_something_count() -> None:
    made_up = {"artist": "Unknown Artist", "title": "Track 01", "album": "Unknown album"}
    # Arabic (Windows-1256) read as Latin-1.
    damaged = {
        key: text.encode("cp1256").decode("latin-1") for key, text in TAGS.items() if key != "track"
    }
    plain = {"artist": "Fairuz", "title": "Zahrat al-Mada'en"}
    good = sound(1, "mp3", 192, rel="Downloads/a (1).mp3", **plain)
    for poor in (made_up, damaged, {"artist": "????", "title": "???", "album": "??"}):
        assert keeper(AUDIO, sound(2, "mp3", 192, rel="Music/a.mp3", **poor), good) == (
            1,
            "kept: more complete tags (artist, title)",
        )
    # Damaged text can often be repaired, so it is better than none.
    assert keeper(AUDIO, sound(3, "mp3", 192), sound(4, "mp3", 192, **damaged)) == (
        4,
        "kept: has tags, though their text is damaged",
    )
    [score] = SoundTagsRule().score_group([sound(5, track="0/0", **made_up)])
    assert score.value == 0 and score.reason == ""
    accents = {"artist": "Édith Piaf", "title": "Non, je ne regrette rien", "album": "Olympia"}
    assert SoundTagsRule().score_group([sound(6, **accents)])[0].value == 3


def test_a_louder_copy_is_not_better() -> None:
    quiet = sound(1, "mp3", 192, heard=heard(18_500))
    profile = heard(18_500)
    louder = SoundProfile(tuple(v + 9 for v in profile.levels), profile.wall, profile.side, True)
    files = [quiet, sound(2, "mp3", 192, heard=louder)]
    for rule in (LosslessRule(), SoundQualityRule()):
        assert len({score.value for score in rule.score_group(files)}) == 1


def test_damaged_measurements_are_as_good_as_none() -> None:
    meta = sound(1, "flac", 700).metadata
    broken = cand(1, "a.flac", meta=meta, media=MediaType.AUDIO, features={FEATURE_SOUND: b"x"})
    assert keeper(AUDIO, broken, sound(2, "mp3", 320))[0] == 1


@pytest.mark.parametrize(
    "name",
    [
        "PTT-20240102-WA0001.opus",  # WhatsApp
        "WhatsApp Ptt 2024-01-02 at 10.11.12.ogg",
        "audio_2024-01-02_10-11-12.ogg",  # Telegram
        "signal-2024-01-02-10-11-12-345.m4a",
        "Voice 003.m4a",  # recorder apps
        "Recording 12.wav",
        "New Recording 5.m4a",
        "20240102_101112.m4a",
        "note.amr",
    ],
)
def test_the_name_of_a_messenger_or_recorder_beats_a_chosen_one(name: str) -> None:
    original = sound(2, "opus", 16, rel=f"Saved/deep/{name}", mtime_ns=BASE_MTIME_NS + 10**15)
    chosen = sound(1, "opus", 16, rel="for mother.opus")
    found, reason = keeper(VOICE, chosen, original)
    assert found == 2
    assert reason.split(",")[0] in {
        "kept: name or format of a voice recorder",
        "kept: name of a recorder",
    }


@pytest.mark.parametrize(
    ("original", "converted"),
    [
        ("PTT-20240102-WA0001.opus", "PTT-20240102-WA0001.mp3"),
        ("audio_2024-01-02_10-11-12.ogg", "audio_2024-01-02_10-11-12.wav"),
        ("signal-2024-01-02-101112.aac", "signal-2024-01-02-101112.flac"),
    ],
)
def test_a_converted_note_keeps_its_name_but_is_not_the_original(
    original: str, converted: str
) -> None:
    """Even when the converted file looks older, as copying can make it."""
    note = sound(2, "opus", 16, rel=original, mtime_ns=BASE_MTIME_NS + 10**15)
    other = sound(1, "mp3", 128, rel=converted)
    assert keeper(VOICE, other, note) == (2, "kept: name or format of a voice recorder")
    assert keeper(VOICE, other, sound(3, "mp3", 128, rel="for mother.mp3"))[0] == 1


def test_a_forwarded_note_loses_to_the_first() -> None:
    day = 86_400 * 10**9
    first = sound(2, "opus", 16, rel="PTT-20240102-WA0001.opus")
    sent_on = sound(1, "opus", 16, rel="PTT-20240105-WA0003.opus", mtime_ns=BASE_MTIME_NS + 3 * day)
    assert keeper(VOICE, sent_on, first)[0] == 2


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
