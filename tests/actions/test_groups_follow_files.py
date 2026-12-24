"""Property: whatever is applied, undone, taken away, put back and decided, the library shows
the groups a new search would find, and undoing everything gives back the first state exactly.

The new search runs on a copy of the library, so that the one under test never searches again.
"""

from __future__ import annotations

import hashlib
import io
import itertools
import os
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mediasift.actions.recovery import recover
from mediasift.api import BURST, CHOICES, EXACT, SIMILAR, GroupInfo, Library
from mediasift.core.types import FileStatus
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo
from tests.actions.test_plan_world import Crash, World
from tests.actions.test_recovery import REMOVE_CRASHES, prepared
from tests.media.images import build_exif, save_jpeg, scene

MTIME = 1_600_000_000 * 10**9
_COUNTER = itertools.count()
_PROPERTY = settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)


class Life:
    """A library, its folder of media, and a place outside it for files that are taken away.

    ``back`` holds how to take back every step that changed files, the last one first.
    """

    def __init__(self, folder: Path, make: Callable[[Path], None], kinds: Iterable[str]) -> None:
        self.folder = folder
        self.media, self.away = folder / "media", folder / "away"
        self.media.mkdir(parents=True)
        self.away.mkdir()
        make(self.media)
        self.first_names = self.names()
        self.library = Library.open(folder / "library")
        self.library.add_root(self.media)
        self.library.scan()
        self.kinds = tuple(kinds)
        search(self.library, self.kinds)
        # What the search compared: content, size and time of every file, by its number.
        self.compared = {
            record.id: (digest(record.path), *state(record.path))
            for record in FilesRepo(self.library._db).iter_present()
        }
        self.back: list[Callable[[], None]] = []
        self.taken: list[tuple[Path, Path]] = []
        self.applied: list[int] = []
        self.can_go_back = True

    def names(self) -> list[str]:
        return sorted(p.name for p in self.media.iterdir() if p.is_file())

    def _any(self, pick: int) -> Path | None:
        names = self.names()
        return self.media / names[pick % len(names)] if names else None

    def _elsewhere(self) -> Path:
        return self.away / f"{next(_COUNTER)}"

    # --- what can happen; ``pick`` chooses among whatever there is ---

    def take(self, pick: int) -> None:
        """The person moves a file out of the folder."""
        if (path := self._any(pick)) is not None:
            pair = (path, self._elsewhere())
            os.rename(*pair)
            self.taken.append(pair)
            self.back.append(lambda: self._return(pair))
            self.library.scan()

    def bring(self, pick: int) -> None:
        """And puts one back, where its place is still free."""
        if pairs := [pair for pair in self.taken if not pair[0].exists()]:
            self._return(pairs[pick % len(pairs)])
            self.library.scan()

    def _return(self, pair: tuple[Path, Path]) -> None:
        if pair in self.taken:
            self.taken.remove(pair)
            os.rename(pair[1], pair[0])

    def touch(self, pick: int) -> None:
        """Another time, the same content."""
        if (path := self._any(pick)) is not None:
            _, mtime = state(path)
            os.utime(path, ns=(MTIME, mtime + (1 + pick) * 10**9))
            self.back.append(lambda: os.utime(path, ns=(mtime, mtime)))
            self.library.scan()

    def replace(self, pick: int) -> None:
        """Another picture under a name that is there: written into the file (and so under all
        its names), or put in its place."""
        if (path := self._any(pick)) is None:
            return
        if pick % 2:
            data, (_, mtime) = path.read_bytes(), state(path)
            path.write_bytes(stranger())

            def undo() -> None:
                path.write_bytes(data)
                os.utime(path, ns=(mtime, mtime))
        else:
            kept = self._elsewhere()
            os.rename(path, kept)
            path.write_bytes(stranger())

            def undo() -> None:
                path.unlink()
                os.rename(kept, path)

        self.back.append(undo)
        self.library.scan()

    def occupy(self, pick: int) -> None:
        """Another picture under the name of a file that is gone, as after an apply."""
        if free := sorted(set(self.first_names) - set(self.names())):
            path = self.media / free[pick % len(free)]
            path.write_bytes(stranger())
            self.back.append(path.unlink)
            self.library.scan()

    def apply(self, pick: int) -> None:
        kind = self.kinds[pick % len(self.kinds)]
        shown = {g.id: g for g in self.library.iter_groups(kind)}
        plan, info = self.library.apply(kind)
        assert info.count("done") == len(plan.files)
        for item, result in zip(plan.files, info.results, strict=True):
            # Only what was compared, whoever marked it and whatever lies there now.
            assert result.stored is not None and item.file_id == result.file_id
            assert digest(result.stored) == self.compared[item.file_id][0]
            # Never out of a group whose kept copy is gone, nor out of one nobody can see.
            assert item.group_id in shown
            here = {m.path: m.file_id for m in shown[item.group_id].members if m.decision == "keep"}
            assert item.keepers and set(item.keepers) <= here.keys()
            for path in item.keepers:
                assert digest(path) == self.compared[here[path]][0]
        if info.session_id is not None and plan.files:
            session = info.session_id
            self.applied.append(session)
            self.back.append(lambda: self._take_back(session))

    def undo(self, _pick: int = 0) -> None:
        if self.applied:
            self._take_back(self.applied[-1])

    def _take_back(self, session: int) -> None:
        if session in self.applied:
            self.applied.remove(session)
            info = self.library.undo(session)
            assert info.count("done") == len(info.results)
            # Its place was taken: the scanner may then tell it from the first file no more.
            self.can_go_back &= all(r.stored == r.path for r in info.results)
            self.library.scan()

    def decide(self, pick: int) -> None:
        kind, pick = self.kinds[pick % len(self.kinds)], pick // len(self.kinds)
        if groups := list(self.library.iter_groups(kind)):
            group = groups[pick % len(groups)]
            member = group.members[pick // 7 % len(group.members)]
            self.library.decide(group.id, member.file_id, CHOICES[pick % 3])

    def suggest(self, pick: int) -> None:
        self.library.suggest(self.kinds[pick % len(self.kinds)])

    # --- looking ---

    @contextmanager
    def searched_again(self) -> Iterator[Library]:
        copy = self.folder / f"copy{next(_COUNTER)}"
        copy.mkdir()
        self.library._db.execute("VACUUM INTO ?", (str(copy / "library.db"),))
        with Library.open(copy) as library:
            search(library, self.kinds)
            yield library

    def state(self) -> list[object]:
        """Everything the interfaces show about the groups."""
        found: list[object] = []
        for kind in self.kinds:
            found += [tuple(self.library.iter_groups(kind)), self.library.decision_tally(kind)]
            found += [self.library.count_groups(kind), self.library.plan(kind)]
        return found

    def check(self) -> None:
        """The counts and the tally are those of the groups that are listed."""
        for kind in self.kinds:
            groups = list(self.library.iter_groups(kind))
            count = self.library.count_groups(kind)
            assert count.groups == len(groups)
            assert count.reclaimable_bytes == sum(g.reclaimable_bytes for g in groups)
            removed = [m for g in groups for m in g.members if m.decision == "remove"]
            tally = self.library.decision_tally(kind)
            assert tally.files == len(removed)
            assert tally.bytes == sum(m.size for m in removed if m.hardlink_of is None)
            on_disk = {self.media / name for name in self.names()}
            for group in groups:
                assert len(group.members) > 1
                assert {m.path for m in group.members} <= on_disk
                assert self.library.group(group.id) == group

    def unchanged(self) -> set[int]:
        """The files that are as they were when they were compared."""
        records = FilesRepo(self.library._db).iter_present()
        return {r.id for r in records if self.compared.get(r.id, ())[1:] == state(r.path)}

    def end(self) -> None:
        """Everything back to where it was, the last step first."""
        while self.back:
            self.back.pop()()
        self.library.scan()


def digest(path: Path) -> bytes:
    return hashlib.sha256(path.read_bytes()).digest()


def state(path: Path) -> tuple[int, int]:
    found = path.stat()
    return found.st_size, found.st_mtime_ns


def stranger() -> bytes:
    """A picture that is like no other."""
    buffer = io.BytesIO()
    number = next(_COUNTER)
    image = scene(1000 + number, (64, 48))
    image.save(buffer, "JPEG", quality=70)
    return buffer.getvalue() + b"%d" % number


def search(library: Library, kinds: Iterable[str]) -> None:
    find: dict[str, Callable[[], object]] = {
        EXACT: library.find_exact,
        SIMILAR: library.find_similar,
        BURST: library.find_bursts,
    }
    for kind in kinds:
        find[kind]()


_CHANGES = [Life.take, Life.bring, Life.touch, Life.replace, Life.occupy]
moves = st.sampled_from([*_CHANGES, Life.apply, Life.apply, Life.undo])
anything = st.sampled_from(
    [*_CHANGES, Life.apply, Life.apply, Life.undo, Life.decide, Life.decide, Life.suggest]
)
picks = st.integers(0, 200)


# --- exact copies: the same as a new search ---

contents = st.lists(st.integers(0, 3), min_size=3, max_size=8)
links = st.lists(st.integers(0, 7), max_size=2)


def exact_media(files: list[int], linked: list[int]) -> Callable[[Path], None]:
    def make(folder: Path) -> None:
        for n, content in enumerate(files):
            path = folder / f"f{n}.jpg"
            path.write_bytes(b"content %d" % content * (content + 1))
            os.utime(path, ns=(MTIME + n, MTIME + n))
        for n, target in enumerate(linked):
            os.link(folder / f"f{target % len(files)}.jpg", folder / f"link{n}.jpg")

    return make


Found = set[tuple[frozenset[tuple[int, int | None]], int]]


def groups_of(library: Library, among: set[int] | None = None) -> Found:
    """The members of each group, with whose other name they are, and the space it frees; with
    ``among`` as if there were only these files."""
    found = set()
    for group in library.iter_groups(EXACT):
        names: dict[int, list[int]] = {}
        for member in group.members:
            if among is None or member.file_id in among:
                names.setdefault(member.hardlink_of or member.file_id, []).append(member.file_id)
        if len(names) > 1:
            members = frozenset(
                (i, None if i == ids[0] else ids[0]) for ids in names.values() for i in ids
            )
            found.add((members, group.size * (len(names) - 1)))
            assert among is not None or group.reclaimable_bytes == group.size * (len(names) - 1)
    return found


@_PROPERTY
@given(
    files=contents, linked=links, steps=st.lists(st.tuples(anything, picks), min_size=1, max_size=6)
)
def test_exact_groups_are_those_of_a_new_search(
    tmp_path: Path,
    files: list[int],
    linked: list[int],
    steps: list[tuple[Callable[[Life, int], None], int]],
) -> None:
    life = Life(tmp_path / f"case{next(_COUNTER)}", exact_media(files, linked), [EXACT])
    with life.library:
        first = groups_of(life.library)
        life.library.suggest(EXACT)
        for step, pick in steps:
            step(life, pick)
            life.check()
            with life.searched_again() as fresh:
                assert groups_of(life.library) == groups_of(fresh, life.unchanged())
        life.end()
        life.check()
        assert groups_of(life.library) == first or not life.can_go_back


@_PROPERTY
@given(
    files=contents,
    linked=links,
    decided=st.lists(picks, max_size=6),
    suggest=st.booleans(),
    steps=st.lists(st.tuples(moves, picks), min_size=1, max_size=8),
)
def test_undoing_everything_gives_the_first_state(
    tmp_path: Path,
    files: list[int],
    linked: list[int],
    decided: list[int],
    suggest: bool,
    steps: list[tuple[Callable[[Life, int], None], int]],
) -> None:
    life = Life(tmp_path / f"case{next(_COUNTER)}", exact_media(files, linked), [EXACT])
    with life.library:
        if suggest:
            life.library.suggest(EXACT)
        for pick in decided:
            life.decide(pick)
        first = life.state()
        for step, pick in steps:
            step(life, pick)
        life.end()
        assert life.state() == first or not life.can_go_back


# --- pictures: never more than a new search ---


def pictures(folder: Path) -> None:
    """Two scenes, each saved four times a second apart: a burst and similar pictures."""
    for number, (seed, shot) in enumerate(itertools.product((3, 8), range(4))):
        taken = datetime(2024, 5, seed, 10, 0, 4 * shot)
        path = folder / f"p{number}.jpg"
        save_jpeg(
            scene(seed, (320, 240)),
            path,
            quality=92 - 9 * shot,
            exif=build_exif(taken=taken, make="Canon", model="R5"),
        )
        os.utime(path, ns=(MTIME + number, MTIME + number))


def members_of(groups: Iterable[GroupInfo]) -> list[set[int]]:
    return [{m.file_id for m in group.members} for group in groups]


@settings(_PROPERTY, max_examples=12)
@given(steps=st.lists(st.tuples(anything, picks), min_size=1, max_size=5))
def test_other_groups_are_never_more_than_a_new_search_finds(
    tmp_path: Path, steps: list[tuple[Callable[[Life, int], None], int]]
) -> None:
    life = Life(tmp_path / f"case{next(_COUNTER)}", pictures, [SIMILAR, BURST])
    with life.library:
        first = {kind: list(life.library.iter_groups(kind)) for kind in life.kinds}
        assert [len(members_of(groups)) for groups in first.values()] == [2, 2]
        for step, pick in steps:
            step(life, pick)
            life.check()
            with life.searched_again() as fresh:
                for kind in life.kinds:
                    found = members_of(fresh.iter_groups(kind))
                    for shown in members_of(life.library.iter_groups(kind)):
                        assert any(shown <= group for group in found)
                    now, then = life.library.count_groups(kind), fresh.count_groups(kind)
                    assert now.reclaimable_bytes <= then.reclaimable_bytes
        life.end()
        for kind in life.kinds if life.can_go_back else ():
            again = list(life.library.iter_groups(kind))
            assert members_of(again) == members_of(first[kind])
            assert [g.reclaimable_bytes for g in again] == [
                g.reclaimable_bytes for g in first[kind]
            ]


@pytest.mark.parametrize("kind", [SIMILAR, BURST])
def test_moving_pictures_and_back_changes_no_decision(tmp_path: Path, kind: str) -> None:
    life = Life(tmp_path / "case", pictures, [kind])
    with life.library:
        life.library.suggest(kind)
        for pick in (4, 9, 14):
            life.decide(pick)
        first = life.state()
        life.take(0)
        life.apply(0)
        life.take(3)
        assert life.state() != first
        life.end()
        assert life.state() == first


# --- after a crash ---


@pytest.mark.parametrize("point", sorted(REMOVE_CRASHES))
def test_the_groups_are_right_after_a_crash_while_removing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    world = World(tmp_path)

    def shown() -> list[tuple[list[int], int]]:
        groups = MatchesRepo(world.db).iter_groups()
        return [([m.file_id for m in g.members], g.reclaimable_bytes) for g in groups]

    def present() -> tuple[list[int], int]:
        records = FilesRepo(world.db).iter_root(world.root().id)
        ids = [r.id for r in records if r.status is FileStatus.PRESENT]
        return ids, (len(ids) - 1) * len(b"same content")

    try:
        prepared(world)
        first = shown()
        REMOVE_CRASHES[point][0](world, monkeypatch)
        with pytest.raises(Crash):
            world.apply()
        monkeypatch.undo()
        world.backend.before_remove = world.backend.after_remove = None
        world.reopen()
        assert shown() == [present()]
        recover(world.db)
        assert shown() == [present()] != first
        world.undo()
        assert shown() == first
    finally:
        world.close()
