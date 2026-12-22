"""Sound files through the facade: finding, members, suggestions, apply and undo, players, music.

The files are generated once (``tests/media/sound_library.py``). The read-only tests share one
searched library; the ones that move files work on a fresh copy each. Which member is the
centre depends on tiny differences between encoders, so no test assumes it.
"""

from __future__ import annotations

import csv
import dataclasses
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mediasift import api
from mediasift.api import AUDIO_KINDS, AUDIO_TAGS, SIMILAR_AUDIO, VOICE_NOTE, GroupInfo, Library
from mediasift.core import ffmpeg
from mediasift.core.types import FileRecord, FileSignature, MatchKind, MatchMember, MediaType
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.hashing.sound_quality import FEATURE_SOUND, SOUND_VERSION
from mediasift.match.decisions import (
    CLOSE_CALL_REASON,
    LOSSLESS_REASON,
    MORE_SOUND_REASON,
    TAG_HINT_REASON,
)
from tests.actions.move_kit import everything_below, files_below
from tests.media.audio import (
    CD_RATE,
    encode,
    recording,
    requires_ffmpeg,
    retag,
    write_pcm,
)
from tests.media.sound_library import (
    BESIDE,
    CONCERT,
    CUT,
    FILES,
    FLAC,
    FULL,
    MP3,
    NO_END,
    NO_START,
    NOTE,
    OPUS,
    PLAIN,
    SAVED,
    SECONDS,
    SONG_TAGS,
    STUDIO,
    TALKED_OVER,
    TRIMMED,
)

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@dataclass
class Searched:
    lib: Library
    media: Path
    summary: api.AudioSummary


def search(media: Path, library: Path, *, read_only: bool = False) -> Searched:
    lib = Library.open(library)
    lib.add_root(media, read_only=read_only)
    lib.scan()
    summary = lib.find_audio()
    for kind in AUDIO_KINDS:
        lib.suggest(kind)
    return Searched(lib, media, summary)


@pytest.fixture(scope="module")
def searched(sound_source: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Searched]:
    base = tmp_path_factory.mktemp("sound-found")
    shutil.copytree(sound_source, base / "media")
    done = search(base / "media", base / "library")
    yield done
    done.lib.close()


@pytest.fixture
def fresh(sound_source: Path, tmp_path: Path) -> Iterator[Searched]:
    shutil.copytree(sound_source, tmp_path / "media")
    done = search(tmp_path / "media", tmp_path / "library")
    yield done
    done.lib.close()


def names(done: Searched, group: GroupInfo) -> dict[str, api.MemberInfo]:
    return {m.path.relative_to(done.media).as_posix(): m for m in group.members}


def group_with(done: Searched, kind: str, rel: str) -> dict[str, api.MemberInfo]:
    """The one group of ``kind`` that holds ``rel``, its members by relative path."""
    found = [names(done, group) for group in done.lib.iter_groups(kind)]
    [group] = [members for members in found if rel in members]
    return group


def decisions(members: dict[str, api.MemberInfo]) -> dict[str, str | None]:
    return {rel: member.decision for rel, member in members.items()}


# --------------------------------------------------------------------------- finding


def test_find_audio_stores_the_three_kinds(searched: Searched) -> None:
    found = searched.summary
    assert (found.groups, found.voice_groups, found.tag_groups) == (4, 1, 1)
    assert (found.files, found.voice_notes, found.tagged) == (len(FILES), 2, 4)
    assert (found.silent, found.short, found.unreadable, found.unavailable) == (0, 0, 0, 0)
    assert found.unavailable_reason is None and not found.has_issues
    groups = {
        kind: {frozenset(names(searched, group)) for group in searched.lib.iter_groups(kind)}
        for kind in AUDIO_KINDS
    }
    assert groups == {
        SIMILAR_AUDIO: {
            frozenset({FLAC, MP3, OPUS}),
            frozenset({FULL, TRIMMED}),
            frozenset({NO_START, NO_END}),
            frozenset({PLAIN, TALKED_OVER}),
        },
        VOICE_NOTE: {frozenset({NOTE, SAVED})},
        AUDIO_TAGS: {frozenset({STUDIO, CONCERT})},
    }
    counts = [searched.lib.count_groups(kind) for kind in AUDIO_KINDS]
    assert [c.groups for c in counts] == [4, 1, 1] and counts[2].reclaimable_bytes == 0
    assert found.reclaimable_bytes == counts[0].reclaimable_bytes + counts[1].reclaimable_bytes


def test_searching_again_finds_the_same(fresh: Searched) -> None:
    assert fresh.lib.find_audio() == fresh.summary


def test_a_cancelled_search_keeps_the_groups_and_decisions(fresh: Searched) -> None:
    before = {kind: list(fresh.lib.iter_groups(kind)) for kind in AUDIO_KINDS}
    token = api.CancelToken()
    token.cancel()
    with pytest.raises(api.JobCancelled):
        fresh.lib.find_audio(api.JobContext(token))
    assert {kind: list(fresh.lib.iter_groups(kind)) for kind in AUDIO_KINDS} == before


def test_members_carry_tags_and_format(searched: Searched) -> None:
    song = group_with(searched, SIMILAR_AUDIO, FLAC)
    flac = song[FLAC]
    assert (flac.artist, flac.title) == (SONG_TAGS["artist"], SONG_TAGS["title"])
    assert (flac.album, flac.track) == (SONG_TAGS["album"], SONG_TAGS["track"])
    assert (flac.audio_codec, flac.lossless, flac.has_cover) == ("flac", True, True)
    assert (flac.sample_rate, flac.channels) == (22050, 1)
    assert flac.duration == pytest.approx(SECONDS, abs=0.1)
    opus = song[OPUS]
    assert (opus.artist, opus.lossless, opus.has_cover) == (None, False, False)
    assert opus.bitrate is not None and 20_000 < opus.bitrate < 90_000
    details = searched.lib.file_details(flac.file_id)
    for name in ("artist", "album", "title", "track", "sample_rate", "channels", "lossless"):
        assert getattr(details, name) == getattr(flac, name)
    assert (details.has_cover, details.audio_codec, details.fps) == (True, "flac", None)
    assert details.duration == flac.duration and details.bitrate == flac.bitrate


def test_the_note_says_how_each_member_matched(searched: Searched) -> None:
    for kind in (SIMILAR_AUDIO, VOICE_NOTE):
        for group in searched.lib.iter_groups(kind):
            [centre] = [m for m in group.members if m.centre]
            assert centre.match_note.endswith("the others were compared with")
    copies = group_with(searched, SIMILAR_AUDIO, FLAC).values()
    assert {m.match_note for m in copies if not m.centre} == {"the same recording"}
    [other] = [m for m in group_with(searched, SIMILAR_AUDIO, FULL).values() if not m.centre]
    when = "later" if other.path.name == Path(FULL).name else "earlier"
    assert f"the same recording, starts {CUT:.1f} s {when}" in other.match_note
    [close] = [m for m in group_with(searched, SIMILAR_AUDIO, PLAIN).values() if not m.centre]
    assert close.match_note == "nearly the same sound"
    [note] = [m for m in group_with(searched, VOICE_NOTE, NOTE).values() if not m.centre]
    assert note.match_note == "the same voice note"
    for hint in group_with(searched, AUDIO_TAGS, STUDIO).values():
        assert hint.match_note == "same artist and title in the tags, sound not compared"


def test_members_carry_the_offset_of_the_evidence(fresh: Searched) -> None:
    [other] = [m for m in group_with(fresh, SIMILAR_AUDIO, FULL).values() if not m.centre]
    sign = 1 if other.path.name == Path(FULL).name else -1
    assert other.offset is not None and other.offset * sign == pytest.approx(CUT, abs=0.03)
    [centre] = [m for m in group_with(fresh, SIMILAR_AUDIO, FULL).values() if m.centre]
    assert centre.offset is None
    assert {m.offset for m in group_with(fresh, AUDIO_TAGS, STUDIO).values()} == {None}


@pytest.mark.parametrize("kind", [MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE])
def test_the_offset_is_given_to_the_millisecond(kind: MatchKind) -> None:
    given = _member(kind, {"offset": 1.337, "ber": 0.0, "coverage": 1.0, "centre_coverage": 1.0})
    assert given.offset == 1.337 and "starts 1.3 s later" in given.match_note
    assert _member(MatchKind.SIMILAR_VIDEO, {"by": "picture", "offset": -0.5}).offset == -0.5
    assert _member(kind, {"centre": True}).offset is None


def _member(kind: MatchKind, evidence: dict[str, Any]) -> api.MemberInfo:
    record = FileRecord(1, 1, Path("a.mp3"), Path("a.mp3"), MediaType.AUDIO, FileSignature(1, 1))
    return api._member_info(kind, MatchMember(1, 0.0, evidence), record)


# --------------------------------------------------------------------------- suggestions


def test_the_lossless_original_is_kept_with_reasons_for_people(searched: Searched) -> None:
    song = group_with(searched, SIMILAR_AUDIO, FLAC)
    assert decisions(song) == {FLAC: "keep", MP3: "remove", OPUS: "remove"}
    assert song[FLAC].reason.startswith("kept: lossless (FLAC)")
    assert "more complete tags (artist, title, album, track, cover)" in song[FLAC].reason


def test_a_better_copy_without_its_start_does_not_replace_the_full_song(
    searched: Searched,
) -> None:
    pair = group_with(searched, SIMILAR_AUDIO, FULL)
    assert decisions(pair) == {FULL: "keep", TRIMMED: "remove"}
    assert pair[FULL].reason == "kept: has sound the others lack"


def test_copies_cut_at_opposite_ends_both_stay(searched: Searched) -> None:
    pair = group_with(searched, SIMILAR_AUDIO, NO_END)
    assert sorted(str(d) for d in decisions(pair).values()) == ["keep", "undecided"]
    [doubtful] = [m for m in pair.values() if m.decision == "undecided"]
    assert doubtful.reason == MORE_SOUND_REASON


def test_somebody_talking_over_the_song_is_a_close_call(searched: Searched) -> None:
    pair = group_with(searched, SIMILAR_AUDIO, PLAIN)
    assert sorted(str(d) for d in decisions(pair).values()) == ["keep", "undecided"]
    [doubtful] = [m for m in pair.values() if m.decision == "undecided"]
    assert doubtful.reason == CLOSE_CALL_REASON


def test_the_voice_note_is_kept_and_its_copy_goes(searched: Searched) -> None:
    pair = group_with(searched, VOICE_NOTE, NOTE)
    assert decisions(pair) == {NOTE: "keep", SAVED: "remove"}


def test_nothing_is_suggested_for_a_tag_hint(searched: Searched) -> None:
    pair = group_with(searched, AUDIO_TAGS, STUDIO)
    assert decisions(pair) == {STUDIO: "undecided", CONCERT: "undecided"}
    assert {m.reason for m in pair.values()} == {TAG_HINT_REASON}
    assert searched.lib.plan(AUDIO_TAGS).files == ()


def test_only_sure_copies_are_in_the_plans(searched: Searched) -> None:
    planned = {
        file.path.relative_to(searched.media).as_posix()
        for kind in AUDIO_KINDS
        for file in searched.lib.plan(kind).files
    }
    assert planned == {MP3, OPUS, TRIMMED, SAVED}


FAKE, SHORT, GOOD = "Music/a.flac", "Music/b.flac", "Downloads/a (1).mp3"


def test_a_flac_made_from_a_low_mp3_and_a_trimmed_one_lose_to_the_full_mp3(tmp_path: Path) -> None:
    """The keeper sees through the first, and ``match.decisions`` never keeps the second."""
    song = recording(8, 14.0, air=-25)
    whole = write_pcm(tmp_path / "work" / "whole.wav", song)
    cut = write_pcm(tmp_path / "work" / "cut.wav", song[int(1.5 * CD_RATE) :])
    low = encode(whole, tmp_path / "work" / "low.mp3", "96k")
    retag(encode(low, tmp_path / "work" / "fake.flac"), tmp_path / "media" / FAKE, SONG_TAGS)
    encode(cut, tmp_path / "media" / SHORT)
    encode(whole, tmp_path / "media" / GOOD, "320k")
    done = search(tmp_path / "media", tmp_path / "library")
    with done.lib:
        members = group_with(done, SIMILAR_AUDIO, GOOD)
        # Neither is kept, and neither is removed without a person looking: a lossless file
        # never goes for a lossy one.
        assert decisions(members) == {GOOD: "keep", FAKE: "undecided", SHORT: "undecided"}
        assert members[FAKE].reason == members[SHORT].reason == LOSSLESS_REASON
        assert "has sound above 15 kHz that another file lacks" in members[GOOD].reason


def test_files_are_listened_to_once_and_only_where_it_matters(
    fresh: Searched, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = FeaturesRepo(fresh.lib._db).iter_values(FEATURE_SOUND, SOUND_VERSION)
    records = FilesRepo(fresh.lib._db).get_many(file_id for file_id, _ in values)
    heard = {record.rel_path.as_posix() for record in records.values()}
    assert heard == {FLAC, MP3, OPUS, FULL, TRIMMED, PLAIN, TALKED_OVER}
    before = {kind: list(fresh.lib.iter_groups(kind)) for kind in AUDIO_KINDS}

    def refuse(*args: object, **options: object) -> None:
        raise AssertionError("decoded again")

    monkeypatch.setattr(ffmpeg, "pcm", refuse)
    for kind in AUDIO_KINDS:
        fresh.lib.suggest(kind)
    assert {kind: list(fresh.lib.iter_groups(kind)) for kind in AUDIO_KINDS} == before


def test_the_user_may_decide_where_nothing_is_suggested(fresh: Searched) -> None:
    [group] = fresh.lib.list_groups(AUDIO_TAGS).groups
    ids = {rel: m.file_id for rel, m in names(fresh, group).items()}
    fresh.lib.decide_many(group.id, {ids[CONCERT]: "keep", ids[STUDIO]: "remove"})
    before = files_below(fresh.media)
    _, applied = fresh.lib.apply(AUDIO_TAGS)
    assert applied.count(api.DONE) == 1 and not (fresh.media / STUDIO).exists()
    fresh.lib.undo()
    assert files_below(fresh.media) == before


# --------------------------------------------------------------------------- apply and undo


def test_applying_everything_then_undo_is_the_identity(fresh: Searched) -> None:
    before = files_below(fresh.media)
    moved = set()
    for kind in AUDIO_KINDS:
        _, applied = fresh.lib.apply(kind)
        moved |= {r.path.relative_to(fresh.media).as_posix() for r in applied.results}
    assert moved == {MP3, OPUS, TRIMMED, SAVED}
    assert set(before) - set(files_below(fresh.media)) == moved
    sessions = [s.id for s in fresh.lib.history() if s.kind == "remove"]
    for session in sessions:
        assert fresh.lib.undo(session).renamed == ()
    assert files_below(fresh.media) == before


def test_nothing_in_a_read_only_folder_is_moved(sound_source: Path, tmp_path: Path) -> None:
    shutil.copytree(sound_source, tmp_path / "media")
    done = search(tmp_path / "media", tmp_path / "library", read_only=True)
    with done.lib as lib:
        assert [lib.plan(kind).files for kind in AUDIO_KINDS] == [(), (), ()]


# --------------------------------------------------------------------------- reports


def test_reports_of_sound_groups(searched: Searched, tmp_path: Path) -> None:
    out = tmp_path / "audio.csv"
    page = tmp_path / "audio.html"
    done = searched.lib.export_report(csv=out, html=page, kind=SIMILAR_AUDIO)
    assert (done.groups, done.files) == (4, 9)
    with out.open(encoding="utf-8-sig", newline="") as stream:
        rows = {Path(row["path"]).name: row for row in csv.DictReader(stream)}
    flac = rows[Path(FLAC).name]
    assert (flac["artist"], flac["title"], flac["album"]) == (
        SONG_TAGS["artist"],
        SONG_TAGS["title"],
        SONG_TAGS["album"],
    )
    assert flac["audio_codec"] == "flac" and int(flac["bitrate"]) > 0
    assert sorted(row["role"] for row in rows.values()).count("centre") == 4
    html = page.read_text(encoding="utf-8")
    assert "فيروز" in html and "MP3, " in html and "nearly the same sound" in html
    hints = tmp_path / "tags.html"
    searched.lib.export_report(html=hints, csv=tmp_path / "tags.csv", kind=AUDIO_TAGS)
    text = hints.read_text(encoding="utf-8")
    assert "maybe the same song, by its tags only" in text and "can be freed" not in text
    assert "tags only" in (tmp_path / "tags.csv").read_text(encoding="utf-8-sig")


# --------------------------------------------------------------------------- players and pictures


def test_the_cover_is_the_picture_of_a_song(searched: Searched) -> None:
    picture = api.load_image(searched.media / FLAC, 32)
    assert max(picture.width, picture.height) == 32
    with pytest.raises(api.ReaderError) as refused:
        api.load_image(searched.media / MP3)
    assert refused.value.kind == "no_picture"


def test_audio_info_and_waveform(searched: Searched) -> None:
    info = api.audio_info(searched.media / FLAC)
    assert (info.codec, info.sample_rate, info.channels, info.has_cover) == (
        "flac",
        22050,
        1,
        True,
    )
    assert info.duration == pytest.approx(SECONDS, abs=0.1)
    # The two files are one recording, and it shows.
    full, cut = (api.load_waveform(searched.media / rel, 120) for rel in (FLAC, OPUS))
    assert full.duration == pytest.approx(SECONDS, abs=0.1) and len(full.peaks) == 120
    assert all(-1 <= low <= high <= 1 for low, high in full.peaks)
    tops = [np.array([high for _, high in wave.peaks]) for wave in (full, cut)]
    assert float(np.corrcoef(*tops)[0, 1]) > 0.8


def test_playing_from_a_position(searched: Searched) -> None:
    blocks = api.open_pcm(searched.media / MP3, start=SECONDS - 2, rate=8000, channels=1)
    played = sum(len(block) for block in blocks) / 2 / 8000
    assert played == pytest.approx(2.0, abs=0.15)
    stopped = api.open_pcm(searched.media / MP3)
    assert len(next(stopped)) == 4410 * 4
    stopped.close()
    with pytest.raises(StopIteration):
        next(stopped)


def test_what_a_player_refuses(searched: Searched, tmp_path: Path) -> None:
    picture = searched.media / BESIDE[0]
    for call in (api.audio_info, api.load_waveform, api.open_pcm):
        with pytest.raises(api.ReaderError) as refused:
            call(picture)
        assert refused.value.kind == "unsupported"
        with pytest.raises(api.ReaderError):
            result = call(tmp_path / "gone.mp3")
            list(result)  # type: ignore[call-overload]
    with pytest.raises(ValueError, match="points"):
        api.load_waveform(searched.media / MP3, 0)
    with pytest.raises(ValueError, match="start"):
        api.open_pcm(searched.media / MP3, start=float("nan"))


# --------------------------------------------------------------------------- music


def test_music_is_organized_by_its_tags_and_comes_back(fresh: Searched) -> None:
    target = fresh.media / "Sorted"
    everything = everything_below(fresh.media)
    plan = fresh.lib.music_plan(target)
    assert everything_below(fresh.media) == everything  # a dry run
    places = {
        f.path.relative_to(fresh.media).as_posix(): f.destination.relative_to(target).as_posix()
        for f in plan.files
    }
    album = "فيروز/القدس في البال"
    assert places == {
        FLAC: f"{album}/01 زهرة المدائن.flac",
        MP3: f"{album}/01 زهرة المدائن.mp3",
        STUDIO: "أم كلثوم/Unknown album/الأطلال.mp3",
        CONCERT: "أم كلثوم/Unknown album/الأطلال.m4a",
    }
    assert {r.code for r in plan.refused} == {"untagged"}
    assert len(plan.refused) == len(FILES) - 4
    assert plan.leftovers == (fresh.media / "Songs",)
    before = files_below(fresh.media)
    done, moved = fresh.lib.organize_music(target)
    assert done == plan and moved.count(api.DONE) == 4
    assert (target / places[FLAC]).is_file() and not (fresh.media / FLAC).exists()
    assert all((fresh.media / rel).exists() for rel in (*BESIDE, NOTE))
    [session] = fresh.lib.history()
    assert (session.kind, session.summary["music"]) == ("organize", True)
    assert session.summary["target"] == str(target)
    assert fresh.lib.music_plan(target).moves == ()  # a second run has nothing to do
    assert fresh.lib.undo().count(api.DONE) == 4
    assert files_below(fresh.media) == before


def test_untagged_files_are_moved_only_when_asked(searched: Searched) -> None:
    target = searched.media / "Sorted"
    plan = searched.lib.music_plan(target, include_untagged=True)
    assert plan.refused == () and len(plan.files) == len(FILES)
    with pytest.raises(api.ConfigError):
        searched.lib.music_plan(target, "{nothing}{ext}")
    with pytest.raises(api.SafetyError):
        searched.lib.music_plan(searched.media.parent / "elsewhere")


def test_the_tag_report(searched: Searched) -> None:
    report = searched.lib.tag_report()
    assert report.files == len(FILES) and report.unread == ()
    assert len(report.untagged) == len(FILES) - 4
    assert {f.path.relative_to(searched.media).as_posix() for f in report.without_album} == {
        STUDIO,
        CONCERT,
    }
    [album] = report.tracks
    assert (album.album_artist, album.files, album.missing) == ("فيروز", 2, ((2, 9),))
    assert report.unavailable_reason is None
    assert {f.name for f in dataclasses.fields(report)} >= {"spellings", "without_artist"}


# --------------------------------------------------------------------------- without ffmpeg


@pytest.fixture
def no_ffmpeg(sound_source: Path, tmp_path: Path) -> Iterator[Searched]:
    """A library whose ``[tools]`` setting names an ffmpeg that does not exist."""
    shutil.copytree(sound_source, tmp_path / "media")
    folder = tmp_path / "library"
    folder.mkdir()
    missing = (tmp_path / "nowhere" / "ffmpeg.exe").as_posix()
    config = f'[tools]\nffmpeg = "{missing}"\nffprobe = "{missing}"\n'
    (folder / "config.toml").write_text(config, encoding="utf-8")
    try:
        done = search(tmp_path / "media", folder)
        yield done
        done.lib.close()
    finally:
        ffmpeg.configure()


def test_without_ffmpeg_everything_says_why_and_nothing_moves(no_ffmpeg: Searched) -> None:
    found = no_ffmpeg.summary
    assert (found.groups, found.voice_groups, found.tag_groups, found.files) == (0, 0, 0, 0)
    assert found.unavailable == len(FILES) and not found.has_issues
    assert found.unavailable_reason is not None and "[tools] ffmpeg" in found.unavailable_reason
    skipped = {s.media_type: s.files for s in no_ffmpeg.lib.stats().skipped}
    assert skipped == {"audio": len(FILES)}
    plan = no_ffmpeg.lib.music_plan(no_ffmpeg.media / "Sorted", include_untagged=True)
    assert plan.files == () and {r.code for r in plan.refused} == {"tags_unread"}
    report = no_ffmpeg.lib.tag_report()
    assert len(report.unread) == len(FILES)
    assert report.unavailable_reason == found.unavailable_reason
    for call in (api.audio_info, api.load_waveform, api.open_pcm):
        with pytest.raises(api.ReaderError) as refused:
            call(no_ffmpeg.media / MP3)
        assert refused.value.kind == "unavailable"
