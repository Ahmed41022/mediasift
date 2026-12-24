"""The group list page on a real library."""

from __future__ import annotations

from dataclasses import replace

import pytest
from pytestqt.qtbot import QtBot

from mediasift.api import BURST, SIMILAR, GroupInfo, Library
from mediasift.gui.groups import GroupsPage
from mediasift.gui.worker import LibraryWorker
from mediasift.report.model import human_size
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import ask
from tests.media.tree import Expected


def shown(qtbot: QtBot, page: GroupsPage, worker: LibraryWorker) -> list[GroupInfo | None]:
    """Refresh and wait until the first page is in and a selection was announced."""
    seen: list[GroupInfo | None] = []
    page.group_selected.connect(seen.append)
    page.refresh()
    qtbot.waitUntil(lambda: bool(seen) and not page.model.loading, timeout=WAIT_MS)
    return seen


def make_page(
    qtbot: QtBot, worker: LibraryWorker, kind: str = "exact", **options: int
) -> GroupsPage:
    page = GroupsPage(worker, kind, **options)
    qtbot.addWidget(page)
    page.show()
    return page


def test_lists_the_groups_with_header_and_selects_the_first(
    qtbot: QtBot, worker: LibraryWorker, tree: Expected
) -> None:
    page = make_page(qtbot, worker)
    seen = shown(qtbot, page, worker)
    qtbot.waitUntil(lambda: "groups" in page.header.text(), timeout=WAIT_MS)
    assert page.model.rowCount() == 5 == len(tree.duplicate_groups)
    expected = f"5 groups, {human_size(tree.reclaimable_bytes)} to free"
    assert page.header.text() == expected
    assert seen == [page.model.group_at(0)] and page.current_group() is seen[0]
    assert page.list.uniformItemSizes()
    reclaim = [page.model.group_at(row).reclaimable_bytes for row in range(5)]  # type: ignore[union-attr]
    assert reclaim == sorted(reclaim, reverse=True)
    assert page.list.isVisibleTo(page) and not page.empty.isVisibleTo(page)


def test_selecting_a_row_emits_the_group(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = make_page(qtbot, worker)
    seen = shown(qtbot, page, worker)
    seen.clear()
    with qtbot.waitSignal(page.group_selected) as signal:
        page.list.setCurrentIndex(page.list.model().index(3, 0))
    assert signal.args[0] is page.model.group_at(3)
    assert seen == [page.model.group_at(3)]


def test_next_and_previous_walk_the_rows_and_stop_at_the_ends(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    page = make_page(qtbot, worker)
    shown(qtbot, page, worker)
    assert not page.select_previous()
    for row in range(1, 5):
        assert page.select_next()
        assert page.current_group() is page.model.group_at(row)
    assert not page.select_next()
    assert page.current_group() is page.model.group_at(4)
    assert page.select_previous() and page.current_group() is page.model.group_at(3)


def test_next_at_the_end_of_the_loaded_rows_fetches_the_next_page(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    page = GroupsPage(worker, "exact", page_size=2)
    qtbot.addWidget(page)
    page.resize(260, 120)  # a window too small to show more than the first page
    page.show()
    shown(qtbot, page, worker)
    qtbot.wait(100)
    assert page.model.rowCount() == 2 and page.model.has_more
    assert page.select_next() and page.current_group() is page.model.group_at(1)
    assert page.select_next()  # the page after is on its way
    qtbot.waitUntil(lambda: page.current_group() is page.model.group_at(2), timeout=WAIT_MS)
    assert page.model.rowCount() >= 3
    while page.select_next():
        qtbot.waitUntil(lambda: not page.model.loading, timeout=WAIT_MS)
    assert page.model.rowCount() == 5 and not page.model.has_more
    assert page.current_group() is page.model.group_at(4)


def test_select_group_by_id(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = make_page(qtbot, worker)
    shown(qtbot, page, worker)
    target = page.model.group_at(2)
    assert target is not None
    assert page.select_group(target.id) and page.current_group() is target
    assert not page.select_group(10_000_000)
    assert page.current_group() is target


def test_refresh_keeps_the_selected_group(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = make_page(qtbot, worker)
    seen = shown(qtbot, page, worker)
    chosen = page.model.group_at(3)
    assert chosen is not None
    page.select_group(chosen.id)
    seen.clear()
    page.refresh()
    qtbot.waitUntil(lambda: bool(seen), timeout=WAIT_MS)
    qtbot.wait(50)
    current = page.current_group()
    assert current is not None and current.id == chosen.id
    assert [group.id if group else None for group in seen] == [chosen.id]  # announced once


def test_refresh_selects_the_first_when_the_group_is_gone(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    page = make_page(qtbot, worker)
    shown(qtbot, page, worker)
    first = page.model.group_at(0)
    assert first is not None
    page.model.replace_group(replace(first, id=424242))  # pretend an unknown group is shown
    page.select_group(424242)
    page.refresh()
    qtbot.waitUntil(lambda: (g := page.current_group()) is not None and g.id == first.id)


def test_replace_group_updates_the_row_and_announces_the_current_one(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    page = make_page(qtbot, worker)
    seen = shown(qtbot, page, worker)
    current = page.current_group()
    other = page.model.group_at(1)
    assert current is not None and other is not None
    keep = replace(current.members[0], decision="keep")
    changed = replace(current, members=(keep, *current.members[1:]))
    seen.clear()
    page.replace_group(changed)
    assert seen == [changed] and page.current_group() is changed
    text = page.model.data(page.model.index(0), 0)
    assert "1 kept" in str(text)
    page.replace_group(replace(other, reclaimable_bytes=other.reclaimable_bytes))
    assert seen == [changed]  # not the current row: no new announcement
    page.replace_group(replace(other, id=999_999))  # not loaded: ignored
    assert page.model.rowCount() == 5


@pytest.mark.parametrize(
    ("kind", "button"),
    [(SIMILAR, "Find similar pictures"), (BURST, "Find bursts")],
)
def test_empty_state_for_a_kind_not_searched(
    qtbot: QtBot, worker: LibraryWorker, kind: str, button: str
) -> None:
    page = make_page(qtbot, worker, kind)
    seen = shown(qtbot, page, worker)
    qtbot.waitUntil(lambda: page.empty.isVisibleTo(page), timeout=WAIT_MS)
    assert seen == [None] and page.current_group() is None
    assert "Not searched yet" in page.empty.text() and button in page.empty.text()
    assert page.header.text().startswith("0 groups")


def test_empty_state_after_a_search_that_found_nothing(qtbot: QtBot, worker: LibraryWorker) -> None:
    worker.submit("search", lambda library, job: library.find_bursts(job), quiet=False)
    with qtbot.waitSignal(worker.changed, timeout=WAIT_MS):
        pass
    page = make_page(qtbot, worker, BURST)
    shown(qtbot, page, worker)
    qtbot.waitUntil(lambda: page.empty.isVisibleTo(page), timeout=WAIT_MS)
    assert page.empty.text() == "No bursts were found."


def test_a_failing_read_is_reported_and_does_not_loop(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = make_page(qtbot, worker, "no-such-kind")
    page.refresh()
    # The count and the page are read one after the other, and both fail.
    qtbot.waitUntil(lambda: not page.model.has_more, timeout=WAIT_MS)
    assert "could not be read" in page.header.text() and page.model.rowCount() == 0


def test_going_on_reads_pages_until_a_group_is_open(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = make_page(qtbot, worker, page_size=1)
    page.list.setMaximumHeight(1)  # so that the view itself asks for no page
    ids = ask(qtbot, worker, lambda library: [g.id for g in library.iter_groups()])

    def keep_all(library: Library) -> None:
        for group_id in ids[:3]:
            members = library.group(group_id).members
            library.decide_many(group_id, dict.fromkeys([m.file_id for m in members], "keep"))

    ask(qtbot, worker, keep_all)
    shown(qtbot, page, worker)
    page.refresh(go_on=True)
    page.refresh()  # another one right behind it does not lose the place
    qtbot.waitUntil(lambda: page.current_group() is not None, timeout=WAIT_MS)
    current = page.current_group()
    assert current is not None and current.id == ids[3]


def test_going_on_when_all_is_decided_shows_the_first_group(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    ask(qtbot, worker, lambda library: library.suggest())
    page = make_page(qtbot, worker, page_size=2)
    shown(qtbot, page, worker)
    page.refresh(go_on=True)
    qtbot.waitUntil(lambda: page.current_group() is not None, timeout=WAIT_MS)
    assert page.current_group() is page.model.group_at(0) and page.model.rowCount() == 5
