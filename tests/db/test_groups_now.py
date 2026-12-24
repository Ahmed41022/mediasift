"""Migration 0008 and ``db.groups_now``: the numbers of a group follow the files that are there."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mediasift.core.errors import LibraryError
from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileRecord,
    FileStatus,
    MatchGroup,
    MatchKind,
    MatchMember,
    Root,
)
from mediasift.db.connection import DATABASE_FILE, Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, GroupCursor, MatchesRepo
from mediasift.db.migrate import load_migrations
from mediasift.db.roots import RootsRepo
from tests.db.conftest import AddFiles

GONE, HERE = FileStatus.MISSING, FileStatus.PRESENT
KEEP, REMOVE, UNDECIDED = Choice.KEEP, Choice.REMOVE, Choice.UNDECIDED
USER, AUTO = DecisionSource.USER, DecisionSource.AUTO
CENTRE = {"centre": True}

Evidence = dict[str, Any]


@pytest.fixture
def matches(db: Database) -> MatchesRepo:
    return MatchesRepo(db)


@pytest.fixture
def files(db: Database) -> FilesRepo:
    return FilesRepo(db)


@pytest.fixture
def abcd(add_files: AddFiles) -> list[int]:
    """Four files of 100, 200, 300 and 400 bytes."""
    return [f.id for f in add_files(*((f"{n}.jpg", n * 100, 1) for n in range(1, 5)))]


def store(
    matches: MatchesRepo,
    kind: MatchKind,
    members: dict[int, Evidence],
    *,
    size: int,
    distances: tuple[float, ...] = (),
    params: Evidence | None = None,
) -> int:
    """One group, the only one of its kind, as a search would store it. Returns its number."""
    distances = distances or (0.0,) * len(members)
    made = tuple(
        MatchMember(file_id, distance, evidence)
        for (file_id, evidence), distance in zip(members.items(), distances, strict=True)
    )
    group = MatchGroup(kind, made, reclaimable_bytes=size)
    matches.replace_run(kind, [group], matcher="test", matcher_version=1, params=params)
    return matches.stored_groups(kind)[0].id


def seen(matches: MatchesRepo, kind: MatchKind) -> tuple[list[int], int] | None:
    """The members and the space of the one group of a kind, or None when it is not shown.

    Every way to ask must agree.
    """
    page = matches.list_groups(kind)
    assert matches.count_groups(kind) == (len(page), sum(g.reclaimable_bytes for g in page))
    assert list(matches.iter_groups(kind, page_size=1)) == page
    (stored,) = matches.stored_groups(kind)
    assert matches.count_gone(kind) == 1 - len(page)
    assert matches.shown([stored.id]) == {g.id for g in page}
    if not page:
        with pytest.raises(LibraryError, match=f"group {stored.id} is not shown now"):
            matches.get_group(stored.id)
        return None
    assert matches.get_group(stored.id) == page[0]
    return [m.file_id for m in page[0].members], page[0].reclaimable_bytes


# --- what each kind needs besides two members ---


def test_exact_copies(matches: MatchesRepo, files: FilesRepo, add_files: AddFiles) -> None:
    a, b, c = (f.id for f in add_files(*((f"{n}.jpg", 50, 1) for n in range(3))))
    store(matches, MatchKind.EXACT, {a: {}, b: {}, c: {}}, size=100)
    files.set_status([a], GONE)
    assert seen(matches, MatchKind.EXACT) == ([b, c], 50)
    files.set_status([c], GONE)
    assert seen(matches, MatchKind.EXACT) is None
    files.set_status([a, c], HERE)
    assert seen(matches, MatchKind.EXACT) == ([a, b, c], 100)


def test_names_of_one_file_free_nothing(
    matches: MatchesRepo, files: FilesRepo, add_files: AddFiles
) -> None:
    """a, b and c are one file under three names, d is a copy of it."""
    a, b, c, d = (f.id for f in add_files(*((f"{n}.jpg", 50, 1) for n in range(4))))
    linked = {a: {}, b: {"hardlink_of": a}, c: {"hardlink_of": a}, d: {}}
    group = store(matches, MatchKind.EXACT, linked, size=50)
    files.set_status([a], GONE)
    assert seen(matches, MatchKind.EXACT) == ([b, c, d], 50)
    # The first name that is left stands for the file, as a new search would have it.
    evidence = {m.file_id: m.evidence for m in matches.get_group(group).members}
    assert evidence == {b: {}, c: {"hardlink_of": b}, d: {}}
    files.set_status([d], GONE)
    assert seen(matches, MatchKind.EXACT) is None  # two names, one file
    files.set_status([a, d], HERE)
    assert {m.file_id: m.evidence for m in matches.get_group(group).members} == linked


STARS = (MatchKind.SIMILAR_IMAGE, MatchKind.SIMILAR_VIDEO)
SOUNDS = (MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE)


@pytest.mark.parametrize("kind", [*STARS, *SOUNDS])
def test_groups_around_a_centre(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int], kind: MatchKind
) -> None:
    a, b, c, d = abcd
    store(matches, kind, {a: CENTRE, b: {}, c: {}, d: {}}, size=600)
    files.set_status([d], GONE)
    assert seen(matches, kind) == ([a, b, c], 300)  # the largest one left stays
    files.set_status([a, d], GONE)
    assert seen(matches, kind) is None  # b and c were never compared for certain
    files.set_status([a], HERE)
    assert seen(matches, kind) == ([a, b, c], 300)
    files.set_status([d], HERE)
    assert seen(matches, kind) == ([a, b, c, d], 600)


@pytest.mark.parametrize("kind", SOUNDS)
def test_identical_sound_files_are_left_to_the_exact_groups(
    matches: MatchesRepo, files: FilesRepo, db: Database, abcd: list[int], kind: MatchKind
) -> None:
    a, b, c, d = abcd
    FeaturesRepo(db).put_many(
        FeatureValue(i, "full", 1, b"same", size, 1) for i, size in ((a, 100), (b, 200))
    )
    store(matches, kind, {a: CENTRE, b: {}, c: {}, d: {}}, size=600)
    files.set_status([d], GONE)
    assert seen(matches, kind) is not None
    files.set_status([c], GONE)
    assert seen(matches, kind) is None
    files.set_status([c, d], HERE)
    store(matches, kind, {a: CENTRE, b: {}, c: {}, d: {}}, size=600, params={"include_exact": True})
    files.set_status([c, d], GONE)
    assert seen(matches, kind) == ([a, b], 100)


def test_clips_need_their_long_video(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int]
) -> None:
    a, b, c, d = abcd
    clip = {"start": 1.0, "end": 2.0}
    store(matches, MatchKind.VIDEO_CLIP, {d: CENTRE, a: clip, b: clip, c: clip}, size=600)
    files.set_status([b], GONE)
    assert seen(matches, MatchKind.VIDEO_CLIP) == ([a, c, d], 400)  # all clips could go
    files.set_status([d], GONE)
    assert seen(matches, MatchKind.VIDEO_CLIP) is None


@pytest.mark.parametrize(
    ("gone", "shown"),
    [
        ((0,), ([1, 2, 3], 500)),
        ((1,), ([0, 2, 3], 400)),  # 5 seconds between the shots beside it
        ((2,), None),  # 6 seconds, more than the search allows
        ((2, 3), ([0, 1], 100)),
    ],
)
def test_bursts_may_have_no_long_pause(
    matches: MatchesRepo,
    files: FilesRepo,
    abcd: list[int],
    gone: tuple[int, ...],
    shown: tuple[list[int], int] | None,
) -> None:
    store(
        matches,
        MatchKind.BURST,
        {key: {"camera": "x"} for key in abcd},
        size=600,
        distances=(0.0, 3.0, 5.0, 9.0),
        params={"burst_seconds": 5},
    )
    files.set_status([abcd[n] for n in gone], GONE)
    expected = None if shown is None else ([abcd[n] for n in shown[0]], shown[1])
    assert seen(matches, MatchKind.BURST) == expected


def test_tag_hints_give_way_to_groups_by_content(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int]
) -> None:
    a, b, c, d = abcd
    store(matches, MatchKind.EXACT, {a: {}, b: {}}, size=100)
    store(matches, MatchKind.AUDIO_TAGS, {d: CENTRE, a: {}, b: {}, c: {}}, size=0)
    files.set_status([d], GONE)
    assert seen(matches, MatchKind.AUDIO_TAGS) == ([a, b, c], 0)
    files.set_status([c], GONE)
    assert seen(matches, MatchKind.AUDIO_TAGS) is None  # the exact group says more
    files.set_status([b], GONE)
    files.set_status([c], HERE)
    assert seen(matches, MatchKind.AUDIO_TAGS) == ([a, c], 0)


def test_every_kind_has_a_rule() -> None:
    """A new kind must say what it needs, or it vanishes with its first file."""
    sql = load_migrations()[7].sql
    assert all(f"'{kind.value}'" in sql for kind in MatchKind)


# --- what changes the numbers ---


@pytest.mark.parametrize("status", [s for s in FileStatus if s is not HERE])
def test_only_present_files_count(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int], status: FileStatus
) -> None:
    store(matches, MatchKind.EXACT, {key: {} for key in abcd[:2]}, size=100)
    files.set_status(abcd[:1], status)
    assert seen(matches, MatchKind.EXACT) is None


@pytest.mark.parametrize("other", [("1.jpg", 101, 1), ("1.jpg", 100, 2)], ids=["size", "time"])
def test_a_changed_file_is_no_member_until_it_is_as_it_was(
    matches: MatchesRepo, abcd: list[int], add_files: AddFiles, other: tuple[str, int, int]
) -> None:
    a, b, c, _ = abcd
    store(matches, MatchKind.SIMILAR_IMAGE, {b: CENTRE, a: {}, c: {}}, size=300)
    add_files(other)
    assert seen(matches, MatchKind.SIMILAR_IMAGE) == ([b, c], 200)
    add_files(("1.jpg", 100, 1))
    assert seen(matches, MatchKind.SIMILAR_IMAGE) == ([a, b, c], 300)
    store(matches, MatchKind.SIMILAR_IMAGE, {a: CENTRE, b: {}, c: {}}, size=300)
    add_files(other)
    assert seen(matches, MatchKind.SIMILAR_IMAGE) is None  # the centre is not what it was


def test_a_scan_may_find_several_files_of_a_group_changed_at_once(
    matches: MatchesRepo, abcd: list[int], add_files: AddFiles
) -> None:
    """In one statement, which would decide how a conflict inside the triggers ends."""
    store(matches, MatchKind.SIMILAR_IMAGE, {abcd[0]: CENTRE, abcd[1]: {}, abcd[2]: {}}, size=300)
    add_files(*((f"{n}.jpg", n * 100, 2) for n in range(1, 4)))
    assert seen(matches, MatchKind.SIMILAR_IMAGE) is None
    add_files(*((f"{n}.jpg", n * 100, 1) for n in range(1, 4)))
    assert seen(matches, MatchKind.SIMILAR_IMAGE) == (abcd[:3], 300)


def test_a_new_search_compares_the_files_as_they_are(
    matches: MatchesRepo, abcd: list[int], add_files: AddFiles
) -> None:
    store(matches, MatchKind.BURST, {i: {} for i in abcd[:2]}, size=100)
    add_files(("1.jpg", 150, 9))
    assert seen(matches, MatchKind.BURST) is None
    store(matches, MatchKind.BURST, {i: {} for i in abcd[:2]}, size=150)
    assert seen(matches, MatchKind.BURST) == (abcd[:2], 150)


def test_a_folder_switched_off_takes_its_files_away(
    matches: MatchesRepo, db: Database, make_root: Callable[[str], Root], add_files: AddFiles
) -> None:
    other = make_root("other")
    (a, b), (c,) = add_files("a.jpg", "b.jpg"), add_files("c.jpg", to=other)
    store(matches, MatchKind.EXACT, {a.id: {}, b.id: {}, c.id: {}}, size=200)
    RootsRepo(db).set_enabled(other.id, False)
    assert seen(matches, MatchKind.EXACT) == ([a.id, b.id], 100)
    RootsRepo(db).set_enabled(a.root_id, False)
    assert seen(matches, MatchKind.EXACT) is None
    RootsRepo(db).set_enabled(a.root_id, True)
    RootsRepo(db).set_enabled(other.id, True)
    assert seen(matches, MatchKind.EXACT) == ([a.id, b.id, c.id], 200)


def test_a_forgotten_file_does_not_come_back(
    matches: MatchesRepo, files: FilesRepo, db: Database, abcd: list[int]
) -> None:
    """The row of a missing file goes when another file takes its place."""
    a, b, c, _ = abcd
    store(matches, MatchKind.SIMILAR_IMAGE, {a: CENTRE, b: {}, c: {}}, size=300)
    with db.transaction():
        db.execute("DELETE FROM files WHERE id = ?", (c,))
    assert seen(matches, MatchKind.SIMILAR_IMAGE) == ([a, b], 100)
    with db.transaction():
        db.execute("DELETE FROM files WHERE id = ?", (a,))
    assert seen(matches, MatchKind.SIMILAR_IMAGE) is None


def test_a_caller_that_stores_a_missing_file_gets_right_numbers(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int]
) -> None:
    files.set_status(abcd[:1], GONE)
    store(matches, MatchKind.BURST, {key: {} for key in abcd[:3]}, size=300)
    assert seen(matches, MatchKind.BURST) == (abcd[1:3], 200)


def test_pages_follow_the_new_order(
    matches: MatchesRepo, files: FilesRepo, add_files: AddFiles
) -> None:
    groups = []
    for n in range(6):
        some = add_files(*((f"{n}-{m}.jpg", 100 + n, 1) for m in range(3)))
        members = tuple(MatchMember(f.id) for f in some)
        groups.append((MatchGroup(MatchKind.EXACT, members, 1.0, 2 * (100 + n)), some))
    matches.replace_run(MatchKind.EXACT, [g for g, _ in groups], matcher="t", matcher_version=1)
    files.set_status([groups[5][1][0].id, *(f.id for f in groups[4][1][:2])], GONE)
    found: list[int] = []
    after = None
    while page := matches.list_groups(MatchKind.EXACT, limit=2, after=after):
        found += [g.reclaimable_bytes for g in page]
        after = GroupCursor.of(page[-1])
    assert found == [206, 204, 202, 200, 105]


# --- all of a change, or nothing ---


def test_a_change_that_fails_leaves_the_numbers(
    matches: MatchesRepo, files: FilesRepo, db: Database, abcd: list[int]
) -> None:
    store(matches, MatchKind.EXACT, {key: {} for key in abcd[:2]}, size=100)
    with pytest.raises(KeyboardInterrupt), db.transaction():
        files.set_status(abcd[:1], GONE)
        raise KeyboardInterrupt
    assert seen(matches, MatchKind.EXACT) == (abcd[:2], 100)
    assert db.execute("SELECT count(*) FROM stale_groups").fetchone() == (0,)
    with db.transaction():
        with pytest.raises(KeyboardInterrupt), db.transaction():
            files.set_status(abcd[:1], GONE)
            raise KeyboardInterrupt
        files.set_status(abcd[2:], GONE)
    assert seen(matches, MatchKind.EXACT) == (abcd[:2], 100)


def test_a_crash_leaves_files_and_numbers_as_they_were_or_as_they_became(
    library: Path, matches: MatchesRepo, files: FilesRepo, db: Database, abcd: list[int]
) -> None:
    """A copy of the database files is what a crash at that moment leaves behind."""
    store(matches, MatchKind.EXACT, {key: {} for key in abcd[:2]}, size=100)

    def after_a_crash(name: str) -> tuple[bool, int]:
        copy = library.parent / name
        copy.mkdir()
        for suffix in ("", "-wal"):
            data = (library / f"{DATABASE_FILE}{suffix}").read_bytes()
            (copy / f"{DATABASE_FILE}{suffix}").write_bytes(data)
        with Database.open(copy) as crashed:
            present = FilesRepo(crashed).get(abcd[0]).status is HERE
            return present, MatchesRepo(crashed).count_groups()[0]

    with db.transaction():
        files.set_status(abcd[:1], GONE)
        assert after_a_crash("before") == (True, 1)
    assert after_a_crash("after") == (False, 0)


def test_what_another_program_changed_is_counted_on_opening(
    library: Path, matches: MatchesRepo, db: Database, abcd: list[int]
) -> None:
    store(matches, MatchKind.EXACT, {key: {} for key in abcd[:2]}, size=100)
    db.close()
    with sqlite3.connect(library / DATABASE_FILE) as conn:
        conn.execute("UPDATE files SET status = 'missing' WHERE id = ?", (abcd[0],))
    conn.close()
    with Database.open(library) as again:
        assert MatchesRepo(again).count_groups() == (0, 0)


def test_an_older_library_gets_the_numbers_of_its_files(tmp_path: Path) -> None:
    folder, media = tmp_path / "library", tmp_path / "media"
    media.mkdir()
    shipped = load_migrations()
    assert shipped[7].name == "groups_now"
    with Database.open(folder, migrations=shipped[:7]) as old, old.transaction():
        RootsRepo(old).add(media)
        for n in range(1, 10):
            status = "missing" if n in (2, 4, 5) else "present"
            old.execute(
                "INSERT INTO files (id, root_id, rel_path, rel_display, rel_key, ext, media_type,"
                " size, mtime_ns, status) VALUES (?, 1, ?, '', ?, '', 'image', 10, 1, ?)",
                (n, b"%d" % n, b"%d" % n, status),
            )
        old.execute(
            "INSERT INTO match_runs (id, kind, matcher, matcher_version, state, created_at)"
            " VALUES (1, 'exact', 'exact', 1, 'done', 'now')"
        )
        for group, members in ((1, (1, 2, 3)), (2, (4, 5, 6)), (3, (7, 8, 9))):
            old.execute(
                "INSERT INTO match_groups (id, run_id, kind, confidence, reclaimable_bytes,"
                " member_count) VALUES (?, 1, 'exact', 1, 20, 3)",
                (group,),
            )
            for member in members:
                old.execute(
                    "INSERT INTO match_members (group_id, file_id) VALUES (?, ?)", (group, member)
                )
    with Database.open(folder) as db:
        matches = MatchesRepo(db)
        assert [(g.id, g.reclaimable_bytes, len(g.members)) for g in matches.list_groups()] == [
            (3, 20, 3),
            (1, 10, 2),
        ]
        FilesRepo(db).set_status([2, 4, 5], HERE)
        assert matches.count_groups() == (3, 60)
        # The files as they are when the library is upgraded count as what was compared.
        with db.transaction():
            db.execute("UPDATE files SET mtime_ns = 2 WHERE id = 7")
        assert matches.count_groups() == (3, 50)


# --- decisions ---


def decided(matches: MatchesRepo, group: int) -> dict[int, Choice]:
    return {i: d.choice for i, d in matches.decisions(group).items()}


@pytest.fixture
def star(matches: MatchesRepo, abcd: list[int]) -> int:
    """Similar pictures: the centre a (100) is kept for b (200) and c (300); d (400) is open."""
    a, b, c, d = abcd
    group = store(matches, MatchKind.SIMILAR_IMAGE, {a: CENTRE, b: {}, c: {}, d: {}}, size=600)
    choices = {a: UNDECIDED, b: KEEP, c: REMOVE, d: REMOVE}
    matches.set_decisions(Decision(group, i, made, AUTO) for i, made in choices.items())
    return group


def test_decisions_about_gone_files_are_kept_but_not_shown(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int], star: int
) -> None:
    a, b, c, d = abcd
    before = matches.decisions(star)
    assert matches.tally(MatchKind.SIMILAR_IMAGE) == (1, 2, 700)
    files.set_status([d], GONE)
    assert decided(matches, star) == {a: UNDECIDED, b: KEEP, c: REMOVE}
    assert matches.tally(MatchKind.SIMILAR_IMAGE) == (1, 1, 300)
    assert matches.stored_decisions([star]) == {star: before}
    files.set_status([d], HERE)
    assert matches.decisions(star) == before


def test_a_suggestion_does_not_outlive_the_file_it_kept(
    matches: MatchesRepo, files: FilesRepo, abcd: list[int], star: int
) -> None:
    a, b, c, d = abcd
    matches.set_decisions([Decision(star, a, KEEP, AUTO)])  # beside b, such as a raw file
    before = matches.decisions(star)
    files.set_status([b], GONE)
    assert decided(matches, star) == {}
    assert matches.tally(MatchKind.SIMILAR_IMAGE) == (0, 0, 0)
    matches.set_decisions([Decision(star, c, REMOVE, USER)])  # the user's own counts
    assert decided(matches, star) == {c: REMOVE}
    assert matches.tally(MatchKind.SIMILAR_IMAGE) == (1, 1, 300)
    matches.set_decisions([Decision(star, a, REMOVE, USER), Decision(star, d, REMOVE, USER)])
    assert decided(matches, star) == {}  # but not when it would leave nothing
    files.set_status([b], HERE)
    assert matches.decisions(star)[b] == before[b]
    assert decided(matches, star) == {a: REMOVE, b: KEEP, c: REMOVE, d: REMOVE}


def test_any_kept_copy_is_as_good_among_exact_ones(
    matches: MatchesRepo, files: FilesRepo, add_files: AddFiles
) -> None:
    a, b, c = (f.id for f in add_files(*((f"{n}.jpg", 50, 1) for n in range(3))))
    group = store(matches, MatchKind.EXACT, {a: {}, b: {}, c: {}}, size=100)
    matches.set_decisions(
        Decision(group, i, made, AUTO) for i, made in ((a, KEEP), (b, KEEP), (c, REMOVE))
    )
    files.set_status([a], GONE)
    assert decided(matches, group) == {b: KEEP, c: REMOVE}
    assert matches.tally(MatchKind.EXACT) == (1, 1, 50)
    files.set_status([a], HERE)
    files.set_status([b], GONE)
    matches.set_decisions([Decision(group, a, UNDECIDED, USER)])
    assert decided(matches, group) == {a: UNDECIDED}


def test_the_tally_counts_a_name_that_is_the_last_of_its_file(
    matches: MatchesRepo, files: FilesRepo, add_files: AddFiles
) -> None:
    a, b, c, d = (f.id for f in add_files(*((f"{n}.jpg", 50, 1) for n in range(4))))
    linked = {a: {}, b: {"hardlink_of": a}, c: {"hardlink_of": a}, d: {}}
    group = store(matches, MatchKind.EXACT, linked, size=50)
    choices = {a: REMOVE, b: REMOVE, c: REMOVE, d: KEEP}
    matches.set_decisions(Decision(group, i, made, USER) for i, made in choices.items())
    assert matches.tally(MatchKind.EXACT) == (1, 3, 50)
    files.set_status([a], GONE)
    assert matches.tally(MatchKind.EXACT) == (1, 2, 50)


def test_a_new_search_carries_what_the_user_decided(
    matches: MatchesRepo, files: FilesRepo, add_files: AddFiles
) -> None:
    records: list[FileRecord] = add_files(*((f"{n}.jpg", 50, 1) for n in range(3)))
    a, b, c = (f.id for f in records)
    group = store(matches, MatchKind.EXACT, {a: {}, b: {}, c: {}}, size=100)
    matches.set_decisions([Decision(group, a, KEEP, USER), Decision(group, b, REMOVE, USER)])
    files.set_status([c], GONE)
    again = store(matches, MatchKind.EXACT, {a: {}, b: {}}, size=50)
    assert decided(matches, again) == {a: KEEP, b: REMOVE}
