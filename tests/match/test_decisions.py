from __future__ import annotations

import os
from pathlib import Path

import pytest

from mediasift.core import paths
from mediasift.core.errors import JobCancelled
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
from mediasift.db.files import FoundFile
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.keeper import default_engine
from mediasift.match.decisions import SuggestSummary, suggest_keepers
from mediasift.match.exact import ExactMatcher
from tests.match.library import Library
from tests.media.tree import ARABIC_DIR, build_tree


def suggest(lib: Library, kind: MatchKind = MatchKind.EXACT) -> SuggestSummary:
    return suggest_keepers(lib.db, kind, JobContext(), engine=default_engine(kind))


def all_decisions(
    lib: Library, kind: MatchKind = MatchKind.EXACT
) -> dict[int, dict[int, Decision]]:
    repo = MatchesRepo(lib.db)
    groups = [group.id for group in repo.iter_groups(kind)]
    found = repo.decisions_many(groups)
    return {group_id: found.get(group_id, {}) for group_id in groups}


def names(lib: Library, root: Root) -> dict[int, str]:
    return {r.id: r.rel_path.as_posix() for r in lib.records(root).values()}


def write(root: Root, rel: str, data: bytes) -> Path:
    path = root.path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def store(lib: Library, kind: MatchKind, *groups: list[FileRecord]) -> None:
    stored = [MatchGroup(kind, tuple(MatchMember(r.id) for r in g)) for g in groups]
    MatchesRepo(lib.db).replace_run(kind, stored, matcher="test", matcher_version=1)


def set_user(lib: Library, group_id: int, file_id: int, choice: Choice) -> None:
    MatchesRepo(lib.db).set_decisions(
        [Decision(group_id, file_id, choice, DecisionSource.USER, "mine")]
    )


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "lib")


def test_planted_groups_get_one_keeper_and_the_rest_removed(tmp_path: Path, lib: Library) -> None:
    root = lib.add_root(tmp_path / "tree")
    build_tree(root.path, seed=3)
    lib.index(root)
    ExactMatcher(lib.db).run(JobContext())
    by_id = names(lib, root)

    summary = suggest(lib)

    found = all_decisions(lib)
    assert len(found) == 5
    assert summary.groups == 5 and summary.skipped == 0
    for decisions in found.values():
        choices = sorted(d.choice for d in decisions.values())
        assert choices.count(Choice.KEEP) == 1
        assert choices.count(Choice.REMOVE) == len(choices) - 1
        assert all(d.source is DecisionSource.AUTO and d.reason for d in decisions.values())
    keepers = {by_id[f] for ds in found.values() for f, d in ds.items() if d.choice is Choice.KEEP}
    assert "2023/IMG_0001.jpg" in keepers
    assert "music/Song.Mp3" in keepers
    assert "backup/IMG_0001 copy.JPG" not in keepers
    assert f"{ARABIC_DIR}/صورة ١.jpg" not in keepers
    removed = [
        d.reason
        for ds in found.values()
        for f, d in ds.items()
        if by_id[f] == "backup/IMG_0001 copy.JPG"
    ]
    assert removed == ["duplicate of IMG_0001.jpg"]
    assert summary.keep == 5 and summary.remove == summary.stored - 5


def test_running_again_gives_the_same_decisions(root: Root, lib: Library) -> None:
    for rel in ("a/one.jpg", "b/two.jpg", "c/d/three.jpg"):
        write(root, rel, b"same")
    store(lib, MatchKind.EXACT, list(lib.index(root).values()))
    suggest(lib)
    first = all_decisions(lib)
    suggest(lib)
    assert all_decisions(lib) == first


def test_the_users_keeper_is_kept_and_the_rest_follows_it(root: Root, lib: Library) -> None:
    write(root, "IMG_0001.jpg", b"x")
    write(root, "IMG_0001 copy.jpg", b"x")
    write(root, "other.jpg", b"x")
    records = lib.index(root)
    store(lib, MatchKind.EXACT, list(records.values()))
    group_id = next(iter(all_decisions(lib)))
    copy = records["IMG_0001 copy.jpg"].id
    set_user(lib, group_id, copy, Choice.KEEP)

    suggest(lib)

    decisions = all_decisions(lib)[group_id]
    assert decisions[copy] == Decision(group_id, copy, Choice.KEEP, DecisionSource.USER, "mine")
    for rel in ("IMG_0001.jpg", "other.jpg"):
        decision = decisions[records[rel].id]
        assert (decision.choice, decision.source) == (Choice.REMOVE, DecisionSource.AUTO)
        assert decision.reason == "duplicate of IMG_0001 copy.jpg"


def test_a_file_the_user_removes_is_never_the_keeper(root: Root, lib: Library) -> None:
    write(root, "IMG_0001.jpg", b"x")
    write(root, "IMG_0001 copy.jpg", b"x")
    records = lib.index(root)
    store(lib, MatchKind.EXACT, list(records.values()))
    group_id = next(iter(all_decisions(lib)))
    best = records["IMG_0001.jpg"].id
    set_user(lib, group_id, best, Choice.REMOVE)

    suggest(lib)

    decisions = all_decisions(lib)[group_id]
    assert decisions[best].source is DecisionSource.USER
    assert decisions[records["IMG_0001 copy.jpg"].id].choice is Choice.KEEP


def test_a_group_the_user_ruled_out_entirely_is_left_alone(root: Root, lib: Library) -> None:
    write(root, "a.jpg", b"x")
    write(root, "b.jpg", b"x")
    records = lib.index(root)
    store(lib, MatchKind.EXACT, list(records.values()))
    group_id = next(iter(all_decisions(lib)))
    for record in records.values():
        set_user(lib, group_id, record.id, Choice.UNDECIDED)

    summary = suggest(lib)

    assert summary.skipped == 1 and summary.stored == 0
    assert all(d.source is DecisionSource.USER for d in all_decisions(lib)[group_id].values())


def test_a_read_only_file_is_kept_and_cannot_be_removed(tmp_path: Path, lib: Library) -> None:
    normal = lib.add_root(tmp_path / "normal")
    locked = lib.add_root(tmp_path / "locked")
    RootsRepo(lib.db).set_read_only(locked.id, True)
    write(normal, "DCIM/IMG_0001.jpg", b"x")
    write(locked, "Downloads/IMG_0001 copy.jpg", b"x")
    write(locked, "IMG_0001 (1).jpg", b"x")
    records = [*lib.index(normal).values(), *lib.index(locked).values()]
    store(lib, MatchKind.EXACT, records)

    suggest(lib)

    decisions = next(iter(all_decisions(lib).values()))
    by_name = {r.rel_path.name: decisions[r.id] for r in records}
    assert by_name["IMG_0001 (1).jpg"].choice is Choice.KEEP
    assert by_name["IMG_0001 (1).jpg"].reason.startswith("kept: in a read-only folder")
    assert by_name["IMG_0001 copy.jpg"].choice is Choice.KEEP
    assert "read-only" in by_name["IMG_0001 copy.jpg"].reason
    assert by_name["IMG_0001.jpg"].choice is Choice.REMOVE


def test_a_group_wholly_in_read_only_folders_is_all_kept(root: Root, lib: Library) -> None:
    RootsRepo(lib.db).set_read_only(root.id, True)
    write(root, "a.jpg", b"x")
    write(root, "b.jpg", b"x")
    store(lib, MatchKind.EXACT, list(lib.index(root).values()))
    suggest(lib)
    decisions = next(iter(all_decisions(lib).values()))
    assert {d.choice for d in decisions.values()} == {Choice.KEEP}


def test_bursts_are_never_thinned_out_automatically(root: Root, lib: Library) -> None:
    for n in range(4):
        write(root, f"IMG_000{n}.jpg", bytes([n]))
    store(lib, MatchKind.BURST, list(lib.index(root).values()))

    summary = suggest(lib, MatchKind.BURST)

    choices = [d.choice for d in next(iter(all_decisions(lib, MatchKind.BURST).values())).values()]
    assert sorted(choices) == [Choice.KEEP, Choice.UNDECIDED, Choice.UNDECIDED, Choice.UNDECIDED]
    assert summary.remove == 0


def test_missing_files_and_disabled_folders_are_never_keepers(tmp_path: Path, lib: Library) -> None:
    root = lib.add_root(tmp_path / "main")
    other = lib.add_root(tmp_path / "other")
    write(root, "DCIM/IMG_0001.jpg", b"x")
    write(root, "plain.jpg", b"x")
    write(root, "copy of plain.jpg", b"x")
    write(other, "DCIM/IMG_0002.jpg", b"x")
    records = {**lib.index(root), **{f"o/{k}": v for k, v in lib.index(other).items()}}
    store(lib, MatchKind.EXACT, list(records.values()))
    gone = records["DCIM/IMG_0001.jpg"]
    lib.files.upsert_many(
        [FoundFile(root.id, gone.rel_path, gone.media_type, gone.signature, FileStatus.MISSING)],
        lib.scan_id,
    )
    RootsRepo(lib.db).set_enabled(other.id, False)

    suggest(lib)

    ((group, decisions),) = all_decisions(lib).items()
    assert {i: d.choice for i, d in decisions.items()} == {
        records["plain.jpg"].id: Choice.KEEP,
        records["copy of plain.jpg"].id: Choice.REMOVE,
    }
    assert MatchesRepo(lib.db).stored_decisions([group]) == {group: decisions}


def test_a_group_whose_files_are_gone_or_ruled_out_is_left_alone(root: Root, lib: Library) -> None:
    write(root, "a.jpg", b"x")
    write(root, "b.jpg", b"x")
    store(lib, MatchKind.EXACT, list(lib.index(root).values()))
    ((group, _),) = all_decisions(lib).items()
    RootsRepo(lib.db).set_enabled(root.id, False)
    summary = suggest(lib)
    assert (summary.groups, summary.stored) == (0, 0)
    RootsRepo(lib.db).set_enabled(root.id, True)
    for file_id in names(lib, root):
        set_user(lib, group, file_id, Choice.UNDECIDED)
    summary = suggest(lib)
    assert (summary.skipped, summary.stored) == (1, 0)


def test_suggesting_again_keeps_what_was_said_about_a_file_that_is_gone(
    root: Root, lib: Library
) -> None:
    for name in ("a.jpg", "copy of a.jpg", "copy (2) of a.jpg"):
        write(root, name, b"x")
    records = lib.index(root)
    store(lib, MatchKind.EXACT, list(records.values()))
    suggest(lib)
    ((group, first),) = all_decisions(lib).items()
    (kept,) = (i for i, d in first.items() if d.choice is Choice.KEEP)
    one, _ = (i for i, d in first.items() if d.choice is Choice.REMOVE)

    lib.files.set_status([one], FileStatus.MISSING)
    suggest(lib)
    lib.files.set_status([one], FileStatus.PRESENT)
    assert all_decisions(lib) == {group: first}  # the same file is kept, so nothing changed

    lib.files.set_status([kept], FileStatus.MISSING)
    suggest(lib)
    lib.files.set_status([kept], FileStatus.PRESENT)
    after = all_decisions(lib)[group]
    # Its suggestion was made for another choice. Now nobody has looked at it beside the new one.
    assert kept not in after
    assert sorted(d.choice for d in after.values()) == [Choice.KEEP, Choice.REMOVE]


def test_other_names_of_the_keeper_are_kept(root: Root, lib: Library) -> None:
    first = write(root, "IMG_0001.jpg", b"x")
    try:
        os.link(first, root.path / "IMG_0001 link.jpg")
    except OSError as exc:  # pragma: no cover - every CI file system has hard links
        pytest.fail(f"hard links are needed here: {exc}")
    write(root, "copy/IMG_0001.jpg", b"x")
    records = lib.index(root)
    store(lib, MatchKind.EXACT, list(records.values()))

    suggest(lib)

    decisions = next(iter(all_decisions(lib).values()))
    assert decisions[records["copy/IMG_0001.jpg"].id].choice is Choice.REMOVE
    linked = [decisions[records[rel].id] for rel in ("IMG_0001.jpg", "IMG_0001 link.jpg")]
    assert [d.choice for d in linked] == [Choice.KEEP, Choice.KEEP]
    assert any("hard link" in d.reason for d in linked)


def test_cancel_stops_before_writing(root: Root, lib: Library) -> None:
    write(root, "a.jpg", b"x")
    write(root, "b.jpg", b"x")
    store(lib, MatchKind.EXACT, list(lib.index(root).values()))
    token = CancelToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        suggest_keepers(
            lib.db, MatchKind.EXACT, JobContext(token), engine=default_engine(MatchKind.EXACT)
        )
    assert all(not ds for ds in all_decisions(lib).values())


def test_reasons_are_plain_text_with_arabic_names(root: Root, lib: Library) -> None:
    write(root, "صورة.jpg", b"x")
    write(root, "صورة - نسخة.jpg", b"x")
    records = lib.index(root)
    store(lib, MatchKind.EXACT, list(records.values()))
    suggest(lib)
    decisions = next(iter(all_decisions(lib).values()))
    assert decisions[records["صورة.jpg"].id].choice is Choice.KEEP
    assert decisions[records["صورة - نسخة.jpg"].id].reason == "duplicate of صورة.jpg"
    assert paths.display_path("صورة.jpg") == "صورة.jpg"
