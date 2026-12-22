"""The music plan (what moves, what stays, one spelling per folder) and the tag report."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mediasift.core.errors import ConfigError, JobCancelled, SafetyError
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.core.types import FileRecord
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.organize.music import (
    TAGS_UNREAD,
    UNTAGGED,
    SpellingGroup,
    folders_with_leftovers,
    propose_tag_edits,
    tag_report,
)
from mediasift.organize.templates import ChangeKind
from tests.actions.move_kit import everything_below
from tests.organize.music_kit import MusicWorld, folders


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MusicWorld]:
    made = MusicWorld(tmp_path)
    yield made
    made.close()


def song(title: str, track: str | None = "1", **tags: Any) -> dict[str, Any]:
    found = {"artist": "Fairuz", "album": "Andaloussiyat", "title": title, "track": track, **tags}
    return {name: value for name, value in found.items() if value is not None}


def nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


# --- what is planned ------------------------------------------------------------------


def test_songs_go_by_artist_album_and_track(world: MusicWorld) -> None:
    world.songs(
        {
            "in/a.MP3": song("Lamma Bada", "3/12"),
            "in/b.flac": song("Ya Man", None),
            "in/My rip.ogg": song("", "4"),
            "in/mix.m4a": song("One", compilation=True),
        }
    )
    assert world.places(world.music_plan()) == {
        "in/a.MP3": "Fairuz/Andaloussiyat/03 Lamma Bada.mp3",
        "in/b.flac": "Fairuz/Andaloussiyat/Ya Man.flac",
        "in/My rip.ogg": "Fairuz/Andaloussiyat/My rip.ogg",
        "in/mix.m4a": "Various Artists/Andaloussiyat/01 One.m4a",
    }


def test_only_sound_files_are_planned(world: MusicWorld) -> None:
    world.write("cover.jpg")
    world.write("clip.mp4", b"video")
    world.songs({"a.mp3": song("A")})
    plan = world.music_plan()
    assert [p.file.rel_path.name for p in plan.files] == ["a.mp3"]
    assert plan.refused == ()


def test_voice_notes_and_unread_files_stay(world: MusicWorld) -> None:
    world.songs(
        {
            "PTT-20240101-WA0001.opus": {"genre": "Speech"},
            "blank.mp3": {"artist": " ", "album": "", "title": ".."},
            "broken.mp3": None,
            "only title.mp3": {"title": "Demo"},
        }
    )
    plan = world.music_plan()
    assert world.places(plan) == {"only title.mp3": "Unknown artist/Unknown album/Demo.mp3"}
    refused = {r.path.name: r for r in plan.refused}
    assert {name: r.code for name, r in refused.items()} == {
        "PTT-20240101-WA0001.opus": UNTAGGED,
        "blank.mp3": UNTAGGED,
        "broken.mp3": TAGS_UNREAD,
    }
    assert "voice note" in refused["blank.mp3"].message
    assert "not been read" in refused["broken.mp3"].message
    assert refused["blank.mp3"].file_id == world.record("blank.mp3").id


def test_untagged_files_when_asked_for(world: MusicWorld) -> None:
    world.songs({"Rec 01.mp3": {}, "broken.mp3": None})
    plan = world.music_plan(include_untagged=True)
    assert world.places(plan) == {"Rec 01.mp3": "Unknown artist/Unknown album/Rec 01.mp3"}
    assert [r.code for r in plan.refused] == [TAGS_UNREAD]


def test_the_checks_of_an_organize_plan_apply(world: MusicWorld) -> None:
    world.songs({"a.mp3": song("A")})
    with pytest.raises(SafetyError) as caught:
        world.music_plan(target=world.folder / "elsewhere")
    assert caught.value.code == "target_outside_root"
    with pytest.raises(ConfigError):
        world.music_plan("{artist}/{nope}{ext}")
    refused = world.music_plan(f"{QUARANTINE_FOLDER}/{{title}}{{ext}}")
    assert refused.files == () and [r.code for r in refused.refused] == ["in_quarantine"]
    cancel = CancelToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        world.music_plan(job=JobContext(cancel))


def test_a_tag_cannot_leave_the_target(world: MusicWorld) -> None:
    nasty = [
        "../..",
        "../../x",
        "C:\\Windows",
        "/etc",
        "\\\\server\\share",
        QUARANTINE_FOLDER,
        "CON",
    ]
    world.songs(
        {
            f"{number}.mp3": song(text, artist=text, album=text, album_artist=text)
            for number, text in enumerate(nasty)
        }
    )
    plan = world.music_plan()
    assert len(plan.files) == len(nasty)
    for planned in plan.files:
        rel = planned.destination.relative_to(world.target())
        assert len(rel.parts) == 3 and ".." not in rel.parts


def test_progress_counts_every_file(world: MusicWorld) -> None:
    world.songs({"a.mp3": song("A"), "b.mp3": {}, "c.mp3": None})
    seen = []
    world.music_plan(job=JobContext(on_progress=seen.append))
    assert (seen[-1].stage, seen[-1].done, seen[-1].total) == ("planning", 3, 3)


# --- one spelling ---------------------------------------------------------------------


def test_an_album_is_not_split_by_small_differences(world: MusicWorld) -> None:
    world.songs(
        {
            "1.mp3": song("A", "1", artist="fairuz ", album="ÉTÉ"),
            "2.mp3": song("B", "2", artist="Fairuz", album="Été"),
            "3.mp3": song("C", "3", artist="Fairuz", album=nfd("Été")),
            "4.mp3": song("D", "4", artist=" FAIRUZ", album="été"),
        }
    )
    plan = world.music_plan()
    assert folders(world.places(plan)) == {"Fairuz/Été"}
    first = plan.files[0]
    assert {(c.kind, c.before, c.after) for c in first.changes} == {
        (ChangeKind.EXISTING, "fairuz", "Fairuz"),
        (ChangeKind.EXISTING, "ÉTÉ", "Été"),
    }


def test_a_tie_does_not_depend_on_the_order_of_the_files(world: MusicWorld) -> None:
    world.songs({"1.mp3": song("A", album="The wall"), "2.mp3": song("B", album="The Wall")})
    assert folders(world.places(world.music_plan())) == {"Fairuz/The Wall"}
    world.songs({"0.mp3": song("C", album="The Wall"), "3.mp3": song("D", album="The wall")})
    assert folders(world.places(world.music_plan())) == {"Fairuz/The Wall"}


def test_other_differences_are_never_merged(world: MusicWorld) -> None:
    names = ["أم كلثوم", "ام كلثوم", "Bjork", "Björk", "The  Wall", "The Wall", "Wall, The"]
    world.songs({f"{number}.mp3": song("A", artist=name) for number, name in enumerate(names)})
    assert folders(world.places(world.music_plan())) == {f"{n}/Andaloussiyat" for n in names}


def test_the_same_album_name_of_two_artists_is_two_albums(world: MusicWorld) -> None:
    world.songs(
        {
            "1.mp3": song("A", artist="Queen", album="Greatest Hits"),
            "2.mp3": song("B", artist="ABBA", album="greatest hits"),
        }
    )
    assert folders(world.places(world.music_plan())) == {
        "Queen/Greatest Hits",
        "ABBA/greatest hits",
    }


def test_a_folder_in_the_target_keeps_its_spelling(world: MusicWorld) -> None:
    world.write("sorted/fairuz/keep.txt", b"there")
    world.songs({"1.mp3": song("A"), "2.mp3": song("B")})
    assert folders(world.places(world.music_plan())) == {"fairuz/Andaloussiyat"}


# --- files that stay behind -----------------------------------------------------------


def test_folders_that_would_leave_covers_and_lyrics(world: MusicWorld) -> None:
    for rel in (
        "with cover/Cover.JPG",
        "with lyrics/a.lrc",
        "with list/all.m3u8",
        "nothing/holiday.jpg",
        "nothing/notes.txt",
        "sorted/Fairuz/Andaloussiyat/cover.jpg",
        "sorted/Fairuz/Andaloussiyat/01 Stays.lrc",
        "no songs/cover.jpg",
        "voice/cover.jpg",
    ):
        world.write(rel)
    (world.path("nothing") / "cover.jpg").mkdir()
    settled = "sorted/Fairuz/Andaloussiyat"
    world.songs(
        {
            "with cover/a.mp3": song("A"),
            "with lyrics/a.mp3": song("B"),
            "with list/a.mp3": song("C"),
            "nothing/a.mp3": song("D"),
            f"{settled}/01 Stays.mp3": song("Stays"),
            f"{settled}/stray.mp3": song("Stray", album="Other"),
            "voice/note.mp3": {},
        }
    )
    left = folders_with_leftovers(world.music_plan())
    assert [folder.name for folder in left] == ["with cover", "with list", "with lyrics"]
    # Lyrics are named after their song, so they stay behind when only that song moves.
    world.write(f"{settled}/stray.lrc")
    assert world.path(settled) in folders_with_leftovers(world.music_plan())


# --- the tag report -------------------------------------------------------------------


def names(files: tuple[FileRecord, ...]) -> list[str]:
    return [file.rel_path.name for file in files]


def spelled(groups: tuple[SpellingGroup, ...], field: str) -> list[tuple[list[str], bool]]:
    return [([s.text for s in g.spellings], g.merged) for g in groups if g.field == field]


def test_report_lists_missing_tags(world: MusicWorld) -> None:
    world.songs(
        {
            "full.mp3": song("A", "1"),
            "no album.mp3": song("A", album=None),
            "no artist.mp3": song("A", "2", artist=None),
            "no title.mp3": song(" ", "2"),
            "no track.mp3": song("A", "0"),
            "note.opus": {},
            "unread.mp3": None,
        }
    )
    report = tag_report(world.db)
    assert report.files == 7
    assert names(report.unread) == ["unread.mp3"]
    assert names(report.untagged) == ["note.opus"]
    assert names(report.without_title) == ["no title.mp3"]
    assert names(report.without_artist) == ["no artist.mp3"]
    assert names(report.without_album) == ["no album.mp3"]
    assert names(report.without_track) == ["no track.mp3"]
    assert report.spellings == ()


def test_report_names_every_spelling_and_whether_the_plan_merges_it(world: MusicWorld) -> None:
    world.songs(
        {
            "1.mp3": song("A", "1", artist="Fairuz", album="The Wall"),
            "2.mp3": song("B", "2", artist="Fairuz", album="The wall"),
            "3.mp3": song("C", "3", artist="fairuz ", album="The Wall"),
            "4.mp3": song("D", "1", artist="أم كلثوم", album="الأطلال"),
            "5.mp3": song("E", "2", artist="أم كلثوم", album="الاطلال"),
            "6.mp3": song("F", "3", artist="ام كلثوم", album="الأطلال"),
            "7.mp3": song("G", "1", artist="Other", album="the wall"),
        }
    )
    report = tag_report(world.db)
    assert spelled(report.spellings, "artist") == [
        (["Fairuz", "fairuz "], True),
        (["أم كلثوم", "ام كلثوم"], False),
    ]
    assert [
        (g.album_artist, [(s.text, s.files) for s in g.spellings], g.merged)
        for g in report.spellings
        if g.field == "album"
    ] == [
        ("Fairuz", [("The Wall", 2), ("The wall", 1)], True),
        ("أم كلثوم", [("الأطلال", 2), ("الاطلال", 1)], False),
    ]
    assert spelled(report.spellings, "album_artist") == []  # nobody has that tag


def test_report_compares_album_artists_with_the_artists_used_instead(world: MusicWorld) -> None:
    world.songs(
        {
            "1.mp3": song("A", "1", album_artist="فيروز", artist="فيروز ومحمد"),
            "2.mp3": song("B", "2", artist="فَيْرُوز"),
        }
    )
    [(spellings, merged)] = spelled(tag_report(world.db).spellings, "album_artist")
    assert set(spellings) == {"فيروز", "فَيْرُوز"} and not merged


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("أحمد", "احمد"),
        ("إيمان", "ايمان"),
        ("آمال", "امال"),
        ("ليلى", "ليلي"),
        ("على", "علی"),  # Persian ye
        ("نجاة", "نجاه"),
        ("محمد", "محـــمد"),
        ("مُحَمَّد", "محمد"),
        ("كاظم", "کاظم"),  # Persian kaf
        ("سلام", "ﺳﻼم"),  # presentation forms
        ("فيروز", "\u200fفيروز\u200e"),
    ],
)
def test_arabic_letter_forms_are_reported_and_never_merged(
    world: MusicWorld, one: str, other: str
) -> None:
    world.songs({"1.mp3": song("A", artist=one), "2.mp3": song("B", artist=other)})
    [group] = [g for g in tag_report(world.db).spellings if g.field == "artist"]
    assert {s.text for s in group.spellings} == {one, other} and not group.merged
    assert len(folders(world.places(world.music_plan()))) == 2


def test_other_letters_are_not_reported_as_one_name(world: MusicWorld) -> None:
    artists = ["سمير", "سمر", "Bjork", "Björk", "حسن", "حسين", "صلاح", "سلاح"]
    world.songs({f"{n}.mp3": song("A", artist=name) for n, name in enumerate(artists)})
    assert tag_report(world.db).spellings == ()


def test_report_finds_gaps_and_repeats(world: MusicWorld) -> None:
    def album(name: str, tracks: list[str], **tags: Any) -> dict[str, dict[str, Any]]:
        return {
            f"{name}/{n}.mp3": song(f"S{n}", track, album=name, **tags)
            for n, track in enumerate(tracks)
        }

    world.songs(
        {
            **album("complete", ["1", "2", "3/3"]),
            **album("gaps", ["2/9", "3/9", "6/9"]),
            **album("twice", ["1", "1", "2"]),
            **album("unnumbered", ["", ""]),
            **album("huge total", ["1/9999"]),
            "discs/1.mp3": song("X", "1", album="discs", disc="1/2"),
            "discs/2.mp3": song("Y", "2", album="Discs"),
            "discs/3.mp3": song("Z", "2/3", album="discs", disc="2/2"),
        }
    )
    found = {
        (t.album, t.disc): (t.files, t.missing, t.repeated) for t in tag_report(world.db).tracks
    }
    assert found == {
        ("gaps", None): (3, ((1, 1), (4, 5), (7, 9)), ()),
        ("twice", None): (3, (), (1,)),
        ("huge total", None): (1, ((2, 9999),), ()),
        ("discs", 2): (1, ((1, 1), (3, 3)), ()),
    }


def test_report_follows_the_plan_and_changes_nothing(world: MusicWorld) -> None:
    world.songs({"a.mp3": song("A")})
    world.songs({"b.mp3": song("B", "1")}, root="archive")
    archive = world.root("archive")
    world.db.execute("UPDATE roots SET read_only = 1 WHERE id = ?", (archive.id,))
    before = everything_below(world.folder)
    report = tag_report(world.db)
    assert report.files == 1  # read-only folders are not organized
    assert report == tag_report(world.db, root_ids=[world.root().id])
    RootsRepo(world.db).set_enabled(world.root().id, False)
    assert tag_report(world.db).files == 0
    changed = set(everything_below(world.folder)) ^ set(before)
    assert all("/library" in name for name, *_ in changed)


# --- proposed edits -------------------------------------------------------------------


def proposed(world: MusicWorld) -> dict[str, dict[str, tuple[str, str, str]]]:
    """By file: each changed tag with its old text, its new text and the reason."""
    found = {}
    for proposal in propose_tag_edits(world.db):
        assert proposal.changes.keys() == proposal.before.keys() == proposal.reasons.keys()
        found[proposal.file.rel_path.as_posix()] = {
            name: (proposal.before[name], text, proposal.reasons[name].value)
            for name, text in proposal.changes.items()
        }
    return found


def test_one_spelling_is_proposed_for_names_that_are_the_same(world: MusicWorld) -> None:
    world.songs(
        {
            "1.mp3": song("A", artist="Björk"),
            "2.mp3": song("B", artist="Björk", album="andaloussiyat"),
            "3.mp3": song("C", artist=nfd("Björk")),
            "4.mp3": song("D", artist="BJÖRK", album_artist="Björk"),
            "5.mp3": song("E", artist="Guest", album_artist="björk"),
            "6.mp3": song("F", artist="Someone else", album="ANDALOUSSIYAT"),
        }
    )
    assert proposed(world) == {
        "2.mp3": {"album": ("andaloussiyat", "Andaloussiyat", "spelling")},
        "3.mp3": {"artist": (nfd("Björk"), "Björk", "spelling")},
        "4.mp3": {"artist": ("BJÖRK", "Björk", "spelling")},
        "5.mp3": {"album_artist": ("björk", "Björk", "spelling")},
    }  # the album of 6 is by somebody else, so it is another album


def test_text_in_the_wrong_character_set_is_repaired_first(world: MusicWorld) -> None:
    garbled = "فيروز".encode("cp1256").decode("latin-1")
    world.songs(
        {
            "1.mp3": song(garbled, artist=garbled, genre=garbled),
            "2.mp3": song("B", artist="فيروز"),
            "3.mp3": song("C", artist="فيروز"),
        }
    )
    repair = (garbled, "فيروز", "encoding")
    assert proposed(world) == {"1.mp3": {"artist": repair, "title": repair, "genre": repair}}


def test_nothing_is_proposed_without_a_sure_answer(world: MusicWorld) -> None:
    world.songs(
        {
            "1.mp3": song("A", artist="أحمد"),
            "2.mp3": song("B", artist="احمد"),  # may be the same name; not for us to say
            "3.mp3": song("C", None, artist=None, album=None),
            "4.mp3": song(""),
            "5.mp3": None,
        }
    )
    before = everything_below(world.root().path)
    assert proposed(world) == {}
    assert everything_below(world.root().path) == before


def test_proposals_follow_the_chosen_folders_and_can_be_cancelled(world: MusicWorld) -> None:
    world.songs({"1.mp3": song("A"), "2.mp3": song("B", artist="FAIRUZ"), "3.mp3": song("C")})
    world.songs({"4.mp3": song("D", artist="fairuz")}, root="archive")
    [proposal] = propose_tag_edits(world.db, root_ids=[world.root().id])
    assert proposal.changes == {"artist": "Fairuz"}
    token = CancelToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        propose_tag_edits(world.db, job=JobContext(token))
