"""The facade shows the groups as they are now: the example that led to it, and the edges."""

from __future__ import annotations

import csv
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from mediasift.api import EXACT, SIMILAR, GroupInfo, Library
from mediasift.core.errors import LibraryError
from mediasift.core.types import FileStatus
from mediasift.db.files import FilesRepo
from tests.media.images import save_jpeg, save_webp, scene


@pytest.fixture
def library(tmp_path: Path) -> Iterator[Library]:
    """``a.jpg``, its copy ``b.jpg`` and a smaller ``c.webp``, searched and suggested."""
    media = tmp_path / "media"
    picture = scene(7, (640, 480))
    save_jpeg(picture, media / "a.jpg", quality=92)
    shutil.copy2(media / "a.jpg", media / "b.jpg")
    save_webp(picture.resize((320, 240)), media / "c.webp")
    with Library.open(tmp_path / "library") as found:
        found.add_root(media)
        found.scan()
        found.find_exact()
        found.find_similar()
        found.suggest(EXACT)
        yield found


def names(group: GroupInfo) -> set[str]:
    return {member.path.name for member in group.members}


def everything(library: Library) -> list[object]:
    """What each way to ask says about both kinds."""
    found: list[object] = [library.stats().groups, library.stats().reclaimable_bytes]
    for kind in (EXACT, SIMILAR):
        found += [
            tuple(library.iter_groups(kind)),
            library.list_groups(kind),
            library.count_groups(kind),
            library.decision_tally(kind),
            library.plan(kind),
        ]
    return found


def test_a_moved_file_is_in_no_list_and_no_number_until_it_is_back(
    library: Library, tmp_path: Path
) -> None:
    before = everything(library)
    (exact,), (similar,) = library.iter_groups(EXACT), library.iter_groups(SIMILAR)
    assert names(similar) == {"a.jpg", "b.jpg", "c.webp"}
    size = exact.size
    assert library.count_groups(EXACT).reclaimable_bytes == size

    _, info = library.apply(EXACT)
    (moved,) = info.results
    assert list(library.iter_groups(EXACT)) == []
    count = library.count_groups(EXACT)
    assert (count.groups, count.reclaimable_bytes, count.gone) == (0, 0, 1)
    assert (library.stats().groups, library.stats().reclaimable_bytes) == (0, 0)
    assert library.decision_tally(EXACT).files == 0
    plan = library.plan(EXACT)
    assert (plan.files, plan.warnings, plan.refused_groups) == ((), (), ())
    (left,) = library.iter_groups(SIMILAR)
    assert names(left) == {"a.jpg", "b.jpg", "c.webp"} - {moved.path.name}
    small = min(member.size for member in left.members)
    assert left.reclaimable_bytes == library.count_groups(SIMILAR).reclaimable_bytes == small
    report = library.export_report(csv=tmp_path / "r.csv", kind=SIMILAR)
    assert (report.groups, report.files, report.reclaimable_bytes) == (1, 2, small)
    with (tmp_path / "r.csv").open(encoding="utf-8-sig", newline="") as file:
        assert moved.path.name not in file.read()
        file.seek(0)
        assert len(list(csv.reader(file))) == 3
    assert library.export_report(html=tmp_path / "r.html", kind=EXACT).groups == 0

    library.undo()
    assert everything(library) == before


def test_a_group_that_is_not_shown_takes_no_decision(library: Library) -> None:
    (group,) = library.iter_groups(EXACT)
    first, second = (member.file_id for member in group.members)
    library.decide(group.id, first, "remove", "mine")
    library.decide(group.id, second, "keep")
    decided = library.group(group.id)
    files = FilesRepo(library._db)
    files.set_status([first], FileStatus.MISSING)
    for change in (
        lambda: library.group(group.id),
        lambda: library.group_member(group.id, second),
        lambda: library.explain_group(group.id),
        lambda: library.decide(group.id, second, "remove"),
        lambda: library.decide_many(group.id, {second: "remove"}),
        lambda: library.restore_decisions(group),
    ):
        with pytest.raises(LibraryError, match=f"group {group.id} is not shown now"):
            change()
    assert library.forget_decisions(group.id) == 0
    files.set_status([first], FileStatus.PRESENT)
    assert library.group(group.id) == decided
    assert library.forget_decisions(group.id) == 2


def test_decisions_about_a_file_that_is_gone_stay_untouched(library: Library) -> None:
    (group,) = library.iter_groups(SIMILAR)
    by_name = {member.path.name: member.file_id for member in group.members}
    a, b, c = by_name["a.jpg"], by_name["b.jpg"], by_name["c.webp"]
    library.decide_many(group.id, {a: "keep", b: "remove", c: "remove"}, "mine")
    decided = library.group(group.id)
    files = FilesRepo(library._db)
    files.set_status([b], FileStatus.MISSING)
    with pytest.raises(LibraryError, match="not in the group"):
        library.decide(group.id, b, "keep")
    with pytest.raises(LibraryError, match="not in the group"):
        library.decide_many(group.id, {a: "keep", b: "keep"})
    with pytest.raises(LibraryError, match="not in group"):
        library.group_member(group.id, b)
    now = library.group(group.id)
    # As Ctrl+Z does after another choice; ``decided`` is older and still shows the third file.
    library.decide(group.id, c, "keep")
    assert library.restore_decisions(now) == now
    library.decide(group.id, c, "keep")
    assert library.restore_decisions(decided) == now
    bare = replace(now, members=tuple(replace(m, decision=None) for m in now.members))
    library.restore_decisions(bare)
    files.set_status([b], FileStatus.PRESENT)
    after = {m.file_id: (m.decision, m.reason) for m in library.group(group.id).members}
    assert after == {a: (None, ""), b: ("remove", "mine"), c: (None, "")}


def test_taking_back_a_choice_leaves_the_suggestions_for_a_file_that_is_gone(
    library: Library, tmp_path: Path
) -> None:
    for name in ("d.jpg", "e.jpg"):
        shutil.copy2(tmp_path / "media" / "a.jpg", tmp_path / "media" / name)
    library.scan()
    library.find_exact()
    library.suggest(EXACT)
    (first,) = library.iter_groups(EXACT)
    kept = next(m.file_id for m in first.members if m.decision == "keep")
    files = FilesRepo(library._db)
    files.set_status([kept], FileStatus.MISSING)
    without = library.group(first.id)
    assert {m.decision for m in without.members} == {None}  # suggested for a file that is gone
    chosen = without.members[0].file_id
    library.decide(first.id, chosen, "keep")
    # Exact copies are all as good, so the others may go again, for the one kept now.
    assert {m.decision for m in library.group(first.id).members} == {"keep", "remove"}
    assert library.restore_decisions(without) == without
    files.set_status([kept], FileStatus.PRESENT)
    after = {m.file_id: m.decision for m in library.group(first.id).members}
    assert after == {m.file_id: m.decision for m in first.members if m.file_id != chosen} | {
        chosen: None
    }


def test_a_scan_that_finds_a_file_gone_and_back(library: Library, tmp_path: Path) -> None:
    before = everything(library)
    path, away = tmp_path / "media" / "a.jpg", tmp_path / "a.jpg"
    path.rename(away)
    assert library.scan().missing == 1
    assert library.count_groups(EXACT).groups == 0
    away.rename(path)
    assert library.scan().restored == 1
    assert everything(library) == before
