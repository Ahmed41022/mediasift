"""Voice notes: what counts as one, what is a copy, and whose group a file belongs to.

The sound is made in NumPy and the fingerprints stored directly, so nothing here needs
ffmpeg; every format is in ``tests/quality/test_audio_quality.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePath

import numpy as np
import pytest

from mediasift.core.errors import JobCancelled
from mediasift.core.types import MatchKind
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.audio_fp import HOP_SECONDS, SAMPLE_RATE, Fingerprint, compare
from mediasift.jobs.context import CancelToken, JobContext, Progress
from mediasift.match.audio import SimilarAudioMatcher
from mediasift.match.sounds import Agreement, SoundFinder, SoundPairs, agreement, confirm
from mediasift.match.voice import (
    MAX_SECONDS,
    STAGE_GROUPS,
    VoiceNoteMatcher,
    looks_like_voice_note,
    near_exact,
)
from tests.match.audio_kit import fingerprint, named_groups, noisy_copy, plant, random_sound
from tests.match.library import Library
from tests.media.audio import add_silence, sentence, speech

R = SAMPLE_RATE
VOICE, AUDIO = MatchKind.VOICE_NOTE, MatchKind.SIMILAR_AUDIO

# --------------------------------------------------------------------------- what is one


@pytest.mark.parametrize(
    "name",
    [
        "PTT-20240102-WA0001.opus",
        "PTT-20240102-WA0001 (1).opus",
        "Copy of ptt-20240102-wa0001.mp3",
        "WhatsApp Ptt 2024-01-02 at 12.00.00.ogg",
        "Voice 003.m4a",
        "Voice_240102_120000.m4a",
        "voice memo.wav",
        "Recording.m4a",
        "New Recording 5.m4a",
        "Recording (12).mp3",
        "call recording 7.m4a",
        "تسجيل ٠٠١.m4a",
        "صوت 001.m4a",
        "anything.amr",
        "AUD-20240102-WA0001.m4a",
        "WhatsApp Audio 2024-01-02 at 12.00.00.ogg",
        "audio_2024-01-02_12-00-00.ogg",
        "audio_1@02-01-2024_12-00-00.ogg",
        "signal-2024-01-02-120000.aac",
    ],
)
def test_names_that_make_a_voice_note(name: str) -> None:
    assert looks_like_voice_note(PurePath("WhatsApp") / name, 20.0)
    assert not looks_like_voice_note(PurePath(name), MAX_SECONDS + 1)


@pytest.mark.parametrize(
    "name",
    [
        "Fairuz - Nassam Alayna El Hawa.opus",
        "melody.ogg",
        "01 Voices.mp3",
        "Voice of the Beehive.mp3",
        "The Recording.mp3",
        "Recording Angel.mp3",
        "Record 3.flac",
        "AUD-20240102-WA0001.mp3",
        "صوت الموسيقى.mp3",
        "Memories.m4a",
    ],
)
def test_music_is_not_a_voice_note(name: str) -> None:
    assert not looks_like_voice_note(PurePath(name), 20.0)


def test_known_channels_decide_what_a_messenger_name_leaves_open() -> None:
    song, note = PurePath("AUD-20240102-WA0001.mp3"), PurePath("AUD-20240102-WA0002.m4a")
    assert looks_like_voice_note(song, 60.0, channels=1)
    assert not looks_like_voice_note(note, 60.0, channels=2)
    # A recorder's own name stands: some record in stereo.
    assert looks_like_voice_note(PurePath("Voice 001.m4a"), 60.0, channels=2)
    assert not looks_like_voice_note(PurePath("melody.opus"), 60.0, channels=1)


# --------------------------------------------------------------------------- what is a copy


def best(a: Fingerprint, b: Fingerprint) -> Agreement:
    match = compare(a, b, max_offset=None)
    assert match is not None
    found = agreement(a, b, [round(match.offset / HOP_SECONDS)])
    assert found is not None
    return found


@pytest.mark.parametrize("speaker", range(3))
def test_the_same_person_saying_similar_things_is_not_a_copy(speaker: int) -> None:
    words = sentence(speaker, 20)
    said = fingerprint(speech(words, speaker=speaker, rate=R))
    others = {
        "two other words": speech([*words[:9], 1, 2, *words[11:]], speaker=speaker, rate=R),
        "another ending": speech([*words[:-3], 3, 4, 5], speaker=speaker, rate=R),
        "two words more": speech([*words, 1, 2], speaker=speaker, rate=R),
        "said again": speech(words, speaker=speaker, take=1, rate=R),
        "another sentence": speech(sentence(speaker + 10, 20), speaker=speaker, rate=R),
        "another speaker": speech(words, speaker=speaker + 1, rate=R),
    }
    loosely = 0
    for name, samples in others.items():
        found = best(said, fingerprint(samples))
        assert not near_exact(found), name
        loosely += confirm(found)
    assert loosely > 0  # some would pass for one recording by the audio matcher's rules


def test_another_word_of_the_same_length_shows_in_its_half_second() -> None:
    """In a longer note it hardly changes the average, and every other limit is kept."""
    said, spliced = speech(sentence(5, 40), rate=R), speech(sentence(5, 40), rate=R)
    spliced[8 * R : 8 * R + R // 2] = speech(sentence(6, 40), rate=R)[8 * R : 8 * R + R // 2]
    found = best(fingerprint(said), fingerprint(spliced))
    assert found.match.compared > 12 and found.match.ber < 0.1
    assert confirm(found) and not near_exact(found)


def test_a_copy_must_agree_more_closely_than_music_has_to() -> None:
    rng = np.random.default_rng(6)
    note = random_sound(rng, 600)
    wrong = np.packbits(rng.random((600, 32)) < 0.195, axis=1).view(">u4").reshape(-1)
    found = best(note, Fingerprint(note.values ^ wrong.astype(np.uint32), note.silent))
    assert found.worst < 0.33 and confirm(found) and not near_exact(found)


def test_copies_of_a_note() -> None:
    samples = speech(sentence(4, 12), rate=R)
    said = fingerprint(samples)
    assert near_exact(best(said, fingerprint(0.4 * samples)))
    assert near_exact(best(said, fingerprint(add_silence(samples, 0.08, 0.3, R))))
    rng = np.random.default_rng(1)
    assert near_exact(best(said, noisy_copy(rng, said, 0.08)))
    # The audio matcher would take these; a voice note must be whole, and start together.
    late, trimmed = add_silence(samples, 1.2, 0.0, R), samples[int(0.1 * samples.size) :]
    for changed in (late, trimmed):
        found = best(said, fingerprint(changed))
        assert confirm(found) and not near_exact(found)


# --------------------------------------------------------------------------- whose it is


def _library(lib: Library, folder: Path) -> tuple[dict[str, Fingerprint], dict[str, set[str]]]:
    """Voice notes and music, and the groups each matcher should make of them."""
    rng = np.random.default_rng(2)
    note, second, song = (random_sound(rng, count) for count in (400, 420, 900))
    files = {
        "PTT-20240102-WA0001.opus": note,
        "forwarded/PTT-20240103-WA0009.opus": noisy_copy(rng, note, 0.03),
        "converted.mp3": noisy_copy(rng, note, 0.05),
        "converted trimmed.mp3": noisy_copy(rng, note, 0.02, start=50),
        "PTT-20240102-WA0002.opus": second,
        "PTT-20240102-WA0002 cut.opus": noisy_copy(rng, second, 0.02, end=50),
        "song.mp3": song,
        "song.opus": noisy_copy(rng, song, 0.03),
        "song cut.m4a": noisy_copy(rng, song, 0.03, end=100),
    }
    return files, {
        VOICE: {
            "PTT-20240102-WA0001.opus",
            "forwarded/PTT-20240103-WA0009.opus",
            "converted.mp3",
        },
        AUDIO: {"song.mp3", "song.opus", "song cut.m4a"},
    }


def _run_voice(lib: Library) -> None:
    VoiceNoteMatcher(lib.db).run(JobContext())


def _run_audio(lib: Library) -> None:
    SimilarAudioMatcher(lib.db).run(JobContext())


@pytest.mark.parametrize(
    "order", [(_run_voice, _run_audio), (_run_audio, _run_voice)], ids=["voice first", "last"]
)
def test_no_file_is_in_both_kinds_of_group_whichever_ran_first(
    lib: Library, tmp_path: Path, order: tuple[Callable[[Library], None], ...]
) -> None:
    files, expected = _library(lib, tmp_path)
    records = plant(lib, lib.add_root(tmp_path / "phone"), files)
    for matcher in order:
        matcher(lib)
    # The trimmed notes are in neither: near-exact copies only, and never music.
    assert named_groups(lib, records, VOICE) == [expected[VOICE]]
    assert named_groups(lib, records, AUDIO) == [expected[AUDIO]]


@pytest.mark.parametrize("voice_first", [True, False])
def test_one_search_for_both_matchers_finds_the_same(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, voice_first: bool
) -> None:
    files, _ = _library(lib, tmp_path)
    plant(lib, lib.add_root(tmp_path / "phone"), files)

    def stored() -> list[tuple[object, ...]]:
        groups = [g for kind in (VOICE, AUDIO) for g in MatchesRepo(lib.db).iter_groups(kind)]
        return [(g.kind, g.members, g.confidence, g.reclaimable_bytes) for g in groups]

    _run_voice(lib)
    _run_audio(lib)
    apart = stored()
    searches = []
    find = SoundFinder.find

    def counted(self: SoundFinder, job: JobContext) -> SoundPairs:
        searches.append(1)
        return find(self, job)

    monkeypatch.setattr(SoundFinder, "find", counted)
    shared = SoundFinder(lib.db)
    matchers = [VoiceNoteMatcher(lib.db, finder=shared), SimilarAudioMatcher(lib.db, finder=shared)]
    for matcher in matchers if voice_first else reversed(matchers):
        matcher.run(JobContext())
    assert stored() == apart and len(searches) == 1


def test_result_and_evidence(lib: Library, tmp_path: Path) -> None:
    files, _ = _library(lib, tmp_path)
    records = plant(lib, lib.add_root(tmp_path / "phone"), files)
    result = VoiceNoteMatcher(lib.db).run(JobContext())
    assert (result.groups, result.files, result.notes, result.confirmed) == (1, 9, 5, 3)
    assert result.unavailable_reason is None or result.fingerprints.unavailable == 0
    (group,) = MatchesRepo(lib.db).iter_groups(VOICE)
    assert sum(1 for m in group.members if m.evidence.get("centre")) == 1
    for member in group.members:
        if not member.evidence.get("centre"):
            assert member.evidence["ber"] == member.distance <= 0.18
            assert member.evidence["coverage"] > 0.95 and member.evidence["offset"] == 0.0
    sizes = [
        r.signature.size for r in records.values() if r.id in {m.file_id for m in group.members}
    ]
    assert group.reclaimable_bytes == result.reclaimable_bytes == sum(sizes) - max(sizes)
    audio = SimilarAudioMatcher(lib.db).run(JobContext())
    assert (audio.voice_notes, audio.confirmed) == (5, 3)


def test_equal_notes_with_other_names_are_one_voice_group(lib: Library, tmp_path: Path) -> None:
    """Equal fingerprints are one sound: one voice-note name makes voice notes of both."""
    rng = np.random.default_rng(3)
    note = random_sound(rng, 200)
    files = {"PTT-20240102-WA0001.opus": note, "for mum.opus": note}
    records = plant(lib, lib.add_root(tmp_path / "phone"), files)
    _run_audio(lib)
    _run_voice(lib)
    assert named_groups(lib, records, AUDIO) == []
    assert named_groups(lib, records, VOICE) == [set(files)]


def test_known_channels_give_a_song_back_to_the_audio_matcher(lib: Library, tmp_path: Path) -> None:
    rng = np.random.default_rng(4)
    song = random_sound(rng, 900)
    files = {"AUD-20240102-WA0001.m4a": song, "song.mp3": noisy_copy(rng, song, 0.04)}
    records = plant(lib, lib.add_root(tmp_path / "phone"), files)
    _run_voice(lib)
    _run_audio(lib)
    assert named_groups(lib, records, VOICE) == [set(files)]
    assert named_groups(lib, records, AUDIO) == []
    stereo = {records["AUD-20240102-WA0001.m4a"].id: 2}
    VoiceNoteMatcher(lib.db, channels=stereo).run(JobContext())
    SimilarAudioMatcher(lib.db, channels=stereo).run(JobContext())
    assert named_groups(lib, records, VOICE) == []
    assert named_groups(lib, records, AUDIO) == [set(files)]


def test_very_short_notes_are_left_to_exact_matching(lib: Library, tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    yes = random_sound(rng, int(1.8 / HOP_SECONDS))
    files = {
        "PTT-20240102-WA0001.opus": yes,
        "PTT-20240102-WA0002.opus": noisy_copy(rng, yes, 0.01),
    }
    records = plant(lib, lib.add_root(tmp_path / "phone"), files)
    result = VoiceNoteMatcher(lib.db).run(JobContext())
    assert (result.groups, result.short) == (0, 2)
    assert named_groups(lib, records, VOICE) == []


def test_cancel_keeps_the_previous_groups(lib: Library, tmp_path: Path) -> None:
    files, expected = _library(lib, tmp_path)
    records = plant(lib, lib.add_root(tmp_path / "phone"), files)
    _run_voice(lib)
    before = MatchesRepo(lib.db).latest_run(VOICE)
    token = CancelToken()

    def cancel(progress: Progress) -> None:
        if progress.stage == STAGE_GROUPS:
            token.cancel()

    with pytest.raises(JobCancelled):
        VoiceNoteMatcher(lib.db).run(JobContext(token, cancel))
    assert MatchesRepo(lib.db).latest_run(VOICE) == before
    assert named_groups(lib, records, VOICE) == [expected[VOICE]]
