"""TagHintMatcher: files whose tags name the same artist and title, a hint and never proof."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileStatus, MatchGroup, MatchKind, MatchMember, MediaMetadata, Root
from mediasift.db.matches import MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.match.tag_hints import (
    TagHintMatcher,
    TagHintResult,
    normalise_artist,
    normalise_title,
    tag_key,
)
from mediasift.organize.metadata import ensure_metadata
from mediasift.readers.audio import AudioReader
from tests.match.library import Library
from tests.media import audio
from tests.media.ffmpeg_util import requires_ffmpeg

# name, artist, title, seconds
Tags = tuple[str, str | None, str | None, float | None]


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "music")


def add(lib: Library, root: Root, *files: Tags) -> None:
    """Index made-up sound files and store their tags, as a reader would have."""
    for name, *_ in files:
        (root.path / name).write_bytes(name.encode())
    records = lib.index(root)
    MetadataRepo(lib.db).put_many(
        MetadataValue(
            records[name].id,
            "audio",
            1,
            MediaMetadata(
                artist=artist,
                title=title,
                duration_ms=None if seconds is None else round(seconds * 1000),
            ),
            records[name].signature.size,
            records[name].signature.mtime_ns,
        )
        for name, artist, title, seconds in files
    )


def run(lib: Library) -> TagHintResult:
    return TagHintMatcher(lib.db).run(JobContext())


def stored(lib: Library) -> list[MatchGroup]:
    return list(MatchesRepo(lib.db).iter_groups(MatchKind.AUDIO_TAGS))


def names(lib: Library, root: Root) -> list[list[str]]:
    by_id = {r.id: rel for rel, r in lib.records(root).items()}
    return sorted(sorted(by_id[m.file_id] for m in g.members) for g in stored(lib))


def same(a: tuple[str, str], b: tuple[str, str]) -> bool:
    first = tag_key(MediaMetadata(artist=a[0], title=a[1]))
    second = tag_key(MediaMetadata(artist=b[0], title=b[1]))
    assert first is not None
    assert second is not None
    return first == second


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (("Nova Band", "Blue Sky"), ("  NOVA   band ", "blue-sky!")),
        (("Nova Band", "Don't Go"), ("Nova Band", "Dont Go")),
        (("Ｎｏｖａ", "Ｓｋｙ"), ("Nova", "Sky")),
        (("Nova", "01 - Blue Sky"), ("Nova", "Blue Sky")),
        (("Nova", "07 Blue Sky"), ("Nova", "3. Blue Sky")),
        (("Nova", "Blue Sky (feat. Rex)"), ("Nova", "Blue Sky")),
        (("Nova feat. Rex", "Blue Sky"), ("Nova ft Rex", "Blue Sky [ft. Rex]")),
        (("Nova", "Blue Sky ft. Rex & Kim"), ("Nova", "Blue Sky")),
        (("Nova", "Blue Sky (Live)"), ("Nova", "Blue Sky - LIVE")),
        (("Nova", "Blue Sky feat. Rex Live"), ("Nova", "Blue Sky (Live)")),
        (("Nova", "Blue Sky (feat. Rex Remix)"), ("Nova", "Blue Sky (Remix)")),
        (("Nova", "Blue Sky (Remastered 2011)"), ("Nova", "Blue Sky")),
        (("Nova", "Blue Sky - 2011 Remaster"), ("Nova", "Blue Sky")),
        # Arabic: hamza forms, final letters, tatweel, diacritics, digits.
        (("أحمد إبراهيم", "آمال"), ("احمد ابراهيم", "امال")),
        (("ليلى", "أغنية الحياة"), ("ليلي", "اغنيه الحياه")),
        (("مُحَمَّد", "حـــبيبي"), ("محمد", "حبيبي")),
        (("فيروز", "رقم ١٢"), ("فيروز", "رقم 12")),
        (("فيروز", "٠٣ - نسم علينا الهوى"), ("فيروز", "نسم علينا الهوى")),
        (("عمرو بمشاركة سارة", "يا ليل"), ("عمرو", "يا ليل (بمشاركة سارة)")),
        (("فيروز\u200f", "يا ليل"), ("فيروز", "يا ليل")),
    ],
)
def test_the_same_song_written_differently(a: tuple[str, str], b: tuple[str, str]) -> None:
    assert same(a, b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (("Nova", "Blue Sky"), ("Nova", "Blue Sky (Live)")),
        (("Nova", "Blue Sky"), ("Nova", "Blue Sky (Remix)")),
        (("Nova", "Blue Sky"), ("Nova", "Blue Sky (Instrumental)")),
        (("Nova", "Blue Sky"), ("Nova", "Blue Sky - Acoustic")),
        (("Nova", "Blue Sky"), ("Nova", "Blue Sky (Live Remastered)")),
        (("Nova", "Blue Sky"), ("Nova", "Blue Sky feat. Rex Live")),
        (("فيروز", "يا ليل"), ("فيروز", "يا ليل (حفلة)")),
        (("فيروز", "يا ليل"), ("فيروز", "يا ليل - موسيقى")),
        (("Nova", "Blue Sky"), ("Vega", "Blue Sky")),
        (("Nova", "7 Years"), ("Nova", "Years")),
        (("Nova", "99 Luftballons"), ("Nova", "Luftballons")),
        (("Nova", "Sonata in C#"), ("Nova", "Sonata in C")),
        (("Nova", "10 ft tall"), ("Nova", "10")),
        (("Nova", "A feat of strength"), ("Nova", "A")),
        (("Nova", "Café"), ("Nova", "Cafe")),
    ],
)
def test_different_songs_and_versions(a: tuple[str, str], b: tuple[str, str]) -> None:
    assert not same(a, b)


@pytest.mark.parametrize(
    ("artist", "title"),
    [
        (None, "Blue Sky"),
        ("Nova", None),
        ("Nova", "   "),
        ("Nova", "?!"),
        ("Unknown artist", "Blue Sky"),
        ("<unknown>", "Blue Sky"),
        ("Various Artists", "Blue Sky"),
        ("V.A.", "Blue Sky"),
        ("فنان غير معروف", "يا ليل"),
        ("Nova", "Track 01"),
        ("Nova", "01 - Track 02"),
        ("Nova", "AudioTrack 3"),
        ("Nova", "01"),
        ("Nova", "Unknown"),
        ("Nova", "AUD-20240101-WA0007"),
        ("Nova", "مقطع صوتي"),
        ("Nova", "مسار ٣"),
        ("Nova", "تسجيل جديد 2"),
        ("Nova", "أغنية 1"),
    ],
)
def test_missing_and_placeholder_tags_never_match(artist: str | None, title: str | None) -> None:
    assert tag_key(MediaMetadata(artist=artist, title=title)) is None


def test_a_damaged_endless_tag_is_left_out_at_once() -> None:
    """Normalising it would take minutes: the work grows with the square of its length."""
    for endless in ("(feat " * 50_000, "a" + " " * 200_000 + "b"):
        assert tag_key(MediaMetadata(artist="Nova", title=endless)) is None
        assert tag_key(MediaMetadata(artist=endless, title="Rain")) is None


def test_numbers_that_are_real_titles_still_count() -> None:
    for title in ("1999", "22", "Song 2", "Various", "أغنية الحياة"):
        assert tag_key(MediaMetadata(artist="Nova", title=title)) is not None


_MARKS = ["\u064e", "\u0654", "\u200f", "\u0301", "\u3099", " "]
_PIECES = st.sampled_from(
    [
        *"aBéßﬁİأإىةـ١²½｡-.'()[]#+017",
        *_MARKS,
        *("feat", "ft", "featuring", "live", "remastered", "بمشاركة", "Track"),
    ]
)
_TEXT = st.one_of(st.text(max_size=30), st.lists(_PIECES, max_size=14).map("".join))


@settings(max_examples=600, deadline=None)
@given(_TEXT)
def test_normalising_twice_changes_nothing(text: str) -> None:
    for normalise in (normalise_artist, normalise_title):
        once = normalise(text)
        assert normalise(once) == once


def test_a_group_of_tags_is_only_a_hint(lib: Library, root: Root) -> None:
    add(
        lib,
        root,
        ("a.mp3", "Nova", "Blue Sky", 200.0),
        ("b.flac", "NOVA", "01 - Blue Sky", 204.0),
        ("live.mp3", "Nova", "Blue Sky (Live)", 200.0),
        ("c.mp3", "فيروز", "نسم علينا الهوى", 180.0),
        ("d.ogg", "فيروز", "نسم علينا الهوي", 181.0),
        ("notags.mp3", None, None, 200.0),
    )
    result = run(lib)
    assert (result.groups, result.files, result.tagged) == (2, 4, 5)
    assert names(lib, root) == [["a.mp3", "b.flac"], ["c.mp3", "d.ogg"]]
    ids = {rel: r.id for rel, r in lib.records(root).items()}
    group = next(g for g in stored(lib) if ids["a.mp3"] in {m.file_id for m in g.members})
    assert group.confidence == 0.3
    assert group.reclaimable_bytes == 0
    by_id = {m.file_id: m for m in group.members}
    assert by_id[ids["b.flac"]].evidence == {
        "artist": "NOVA",
        "title": "01 - Blue Sky",
        "duration": 204.0,
        "centre": True,
    }
    assert by_id[ids["a.mp3"]].evidence == {"artist": "Nova", "title": "Blue Sky", "duration": 200}
    assert (by_id[ids["b.flac"]].distance, by_id[ids["a.mp3"]].distance) == (0, 4)
    assert MatchesRepo(lib.db).decisions(group.id) == {}


@pytest.mark.parametrize(
    ("short", "long", "different"),
    [
        (100.0, 130.0, True),
        (30.0, 39.0, False),  # 23% apart, but not 10 s
        (600.0, 660.0, False),  # 60 s apart, but only 9%
        (100.0, None, False),
    ],
)
def test_very_different_lengths_are_marked(
    lib: Library, root: Root, short: float, long: float | None, different: bool
) -> None:
    add(lib, root, ("a.mp3", "Nova", "Sky", short), ("b.mp3", "Nova", "Sky", long))
    run(lib)
    (group,) = stored(lib)
    assert [m.evidence.get("different_length", False) for m in group.members] == [different] * 2
    assert group.confidence == (0.15 if different else 0.3)


def test_the_centre_is_the_longest_file_and_ties_go_to_the_first(lib: Library, root: Root) -> None:
    add(
        lib,
        root,
        ("a.mp3", "Nova", "Sky", 90.0),
        ("b.mp3", "Nova", "Sky", 100.0),
        ("c.mp3", "Nova", "Sky", 100.0),
        ("d.mp3", "Nova", "Sky", None),
    )
    run(lib)
    (group,) = stored(lib)
    ids = {rel: r.id for rel, r in lib.records(root).items()}
    assert [m.file_id for m in group.members if m.evidence.get("centre")] == [ids["b.mp3"]]


def store(lib: Library, kind: MatchKind, groups: Sequence[Sequence[str]], root: Root) -> None:
    ids = {rel: r.id for rel, r in lib.records(root).items()}
    MatchesRepo(lib.db).replace_run(
        kind,
        [MatchGroup(kind, tuple(MatchMember(ids[n]) for n in group)) for group in groups],
        matcher="test",
        matcher_version=1,
    )


@pytest.mark.parametrize("kind", [MatchKind.EXACT, MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE])
def test_what_a_stronger_group_already_says_is_left_out(
    lib: Library, root: Root, kind: MatchKind
) -> None:
    add(
        lib,
        root,
        ("a.mp3", "Nova", "Sky", 100.0),
        ("b.mp3", "Nova", "Sky", 100.0),
        ("c.mp3", "Nova", "Sea", 100.0),
        ("d.mp3", "Nova", "Sea", 100.0),
        ("e.mp3", "Nova", "Sea", 100.0),
        ("other.mp3", None, None, 100.0),
    )
    # All of "Sky" is held (with one file more); only two of the three "Sea" files are.
    store(lib, kind, [["a.mp3", "b.mp3", "other.mp3"], ["c.mp3", "d.mp3"]], root)
    run(lib)
    assert names(lib, root) == [["c.mp3", "d.mp3", "e.mp3"]]


def test_two_stronger_groups_do_not_add_up(lib: Library, root: Root) -> None:
    add(lib, root, *((f"{n}.mp3", "Nova", "Sky", 100.0) for n in range(4)))
    store(lib, MatchKind.SIMILAR_AUDIO, [["0.mp3", "1.mp3"], ["2.mp3", "3.mp3"]], root)
    run(lib)
    assert names(lib, root) == [["0.mp3", "1.mp3", "2.mp3", "3.mp3"]]


def test_a_huge_group_is_dropped_and_logged(
    lib: Library, root: Root, caplog: pytest.LogCaptureFixture
) -> None:
    add(lib, root, *((f"big{n}.mp3", "Nova", "Intro", 10.0) for n in range(51)))
    add(lib, root, *((f"ok{n}.mp3", "Nova", "Outro", 10.0) for n in range(50)))
    with caplog.at_level(logging.WARNING, logger="mediasift.match.tag_hints"):
        result = run(lib)
    assert (result.groups, result.files) == (1, 50)
    assert "51 files" in caplog.text


def test_missing_files_and_other_media_are_left_out(lib: Library, root: Root) -> None:
    add(
        lib,
        root,
        ("a.mp3", "Nova", "Sky", 10.0),
        ("gone.mp3", "Nova", "Sky", 10.0),
        ("film.mp4", "Nova", "Sky", 10.0),
    )
    lib.files.set_status([lib.records(root)["gone.mp3"].id], FileStatus.MISSING)
    assert run(lib).groups == 0


def test_a_second_run_gives_the_same_groups(lib: Library, root: Root) -> None:
    add(lib, root, ("a.mp3", "Nova", "Sky", 10.0), ("b.mp3", "Nova", "Sky", 12.0))
    run(lib)
    (first,) = stored(lib)
    run(lib)
    (second,) = stored(lib)
    assert (second.members, second.confidence) == (first.members, first.confidence)
    assert second.id != first.id


def test_cancel_keeps_the_previous_groups(lib: Library, root: Root) -> None:
    add(lib, root, ("a.mp3", "Nova", "Sky", 10.0), ("b.mp3", "Nova", "Sky", 10.0))
    run(lib)
    before = stored(lib)
    token = CancelToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        TagHintMatcher(lib.db).run(JobContext(token))
    assert stored(lib) == before


@requires_ffmpeg
@pytest.mark.ffmpeg
def test_tags_are_read_from_files_that_lack_them(tmp_path: Path, lib: Library, root: Root) -> None:
    wav = audio.write_wav(tmp_path / "tune.wav", audio.tone(duration=1.0))
    mp3 = audio.encode(wav, tmp_path / "plain.mp3")
    audio.retag(mp3, root.path / "a.mp3", {"artist": "فيروز", "title": "نسم علينا الهوى"})
    flac = audio.encode(wav, tmp_path / "plain.flac")
    audio.retag(flac, root.path / "b.flac", {"artist": "فيروز", "title": "01 - نسم علينا الهوي"})
    lib.index(root)

    def ensure(job: JobContext) -> int:
        return ensure_metadata(lib.db, job, [AudioReader()], workers=1)

    assert run(lib).groups == 0  # nothing stored yet, and nothing to read it with
    result = TagHintMatcher(lib.db, ensure_metadata=ensure).run(JobContext())
    assert (result.groups, result.tagged) == (1, 2)
    assert names(lib, root) == [["a.mp3", "b.flac"]]
