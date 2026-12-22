"""Fixing tags through the facade: proposals, picking, the outcome, and undo to the last byte."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from mediasift.api import CancelToken, JobContext, Library, TagFix, TagFixPlanInfo
from mediasift.core import ffmpeg
from mediasift.core.errors import ConfigError, JobCancelled, LibraryError, ReaderError
from tests.actions.move_kit import everything_below, files_below
from tests.media.audio import requires_ffmpeg
from tests.media.tag_library import (
    BOTH,
    BROKEN,
    ENCODING,
    FAIRUZ,
    FIXES,
    GOOD,
    LOSSY_TAGS,
    NO_FORMAT,
    SHOUTED,
    SPELLING,
)

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@dataclass
class Songs:
    lib: Library
    media: Path

    def rel(self, path: Path) -> str:
        return path.relative_to(self.media).as_posix()

    def fixes(self, plan: TagFixPlanInfo | None = None) -> dict[str, TagFix]:
        found = plan or self.lib.tag_fix_plan()
        return {self.rel(fix.path): fix for fix in found.fixes}

    def artist(self, rel: str) -> str:
        return ffmpeg.probe(self.media / rel).tags.get("artist", "")


@pytest.fixture
def songs(tagged_source: Path, tmp_path: Path) -> Iterator[Songs]:
    shutil.copytree(tagged_source, tmp_path / "media")
    lib = Library.open(tmp_path / "library")
    lib.add_root(tmp_path / "media")
    lib.scan()
    yield Songs(lib, tmp_path / "media")
    lib.close()
    ffmpeg.configure()


def as_expected(fix: TagFix) -> dict[str, tuple[str, str, str]]:
    assert fix.changes.keys() == fix.before.keys() == fix.reasons.keys()
    return {n: (fix.before[n], text, fix.reasons[n]) for n, text in fix.changes.items()}


def test_the_plan_shows_old_new_and_reason_and_changes_nothing(songs: Songs) -> None:
    before = everything_below(songs.media)
    plan = songs.lib.tag_fix_plan()
    assert {rel: as_expected(fix) for rel, fix in songs.fixes(plan).items()} == FIXES
    [refused] = plan.refused
    assert (songs.rel(refused.path), refused.code) == (NO_FORMAT, "unsupported")
    assert refused.file_id is not None and refused.message and plan.unavailable_reason is None
    assert everything_below(songs.media) == before and songs.lib.history() == ()


def test_fixes_are_picked_by_reason_and_by_file(songs: Songs) -> None:
    encoding = songs.fixes(songs.lib.tag_fix_plan(only=ENCODING))
    assert {rel: set(fix.changes) for rel, fix in encoding.items()} == {
        BROKEN: {"artist"},
        BOTH: {"title"},
    }
    spelling = songs.fixes(songs.lib.tag_fix_plan(only=SPELLING))
    assert {rel: set(fix.changes) for rel, fix in spelling.items()} == {
        SHOUTED: {"artist"},
        BOTH: {"artist"},
        LOSSY_TAGS: {"artist"},
    }
    chosen = songs.lib.tag_fix_plan(files=[spelling[SHOUTED].file_id])
    assert set(songs.fixes(chosen)) == {SHOUTED} and chosen.refused == ()
    assert songs.lib.tag_fix_plan(files=[]).fixes == ()
    with pytest.raises(ConfigError, match="no tag fix is proposed for file 999"):
        songs.lib.tag_fix_plan(files=[999])
    with pytest.raises(ConfigError, match=f"for file {encoding[BROKEN].file_id}$"):
        songs.lib.tag_fix_plan(only=SPELLING, files=[encoding[BROKEN].file_id])
    with pytest.raises(ConfigError, match="a reason is one of encoding, spelling"):
        songs.lib.tag_fix_plan(only="taste")


def test_fixing_then_undo_gives_the_same_bytes(songs: Songs) -> None:
    before = files_below(songs.media)
    plan = songs.lib.tag_fix_plan()
    done = songs.lib.fix_tags({fix.file_id: fix.changes for fix in plan.fixes})
    assert (done.state, done.stopped, done.not_reached, done.problems) == ("partial", None, 0, ())
    assert {songs.rel(r.path): (r.state, r.code) for r in done.results} == {
        BROKEN: ("done", None),
        SHOUTED: ("done", None),
        BOTH: ("done", None),
        LOSSY_TAGS: ("skipped", "tags_lost"),
    }
    assert songs.artist(BROKEN) == FAIRUZ and songs.artist(SHOUTED) == "Björk"
    after = files_below(songs.media)
    assert after[LOSSY_TAGS] == before[LOSSY_TAGS] and after[GOOD] == before[GOOD]
    assert set(songs.fixes()) == {LOSSY_TAGS}  # the new tags are known without another scan
    [session] = songs.lib.history()
    assert (session.id, session.kind) == (done.session_id, "retag")

    undone = songs.lib.undo()
    assert (undone.undone_session, undone.undone_kind) == (done.session_id, "retag")
    assert undone.count("done") == len(undone.results) == 3
    now = files_below(songs.media)
    assert {rel: now[rel] for rel in before} == before
    assert set(songs.fixes()) == set(FIXES)


def test_only_the_given_edits_are_made(songs: Songs) -> None:
    before = files_below(songs.media)
    fix = songs.fixes()[BROKEN]
    done = songs.lib.fix_tags({fix.file_id: {"artist": "My own words", "title": None}})
    assert done.state == "done"
    tags = ffmpeg.probe(songs.media / BROKEN).tags
    assert tags.get("artist") == "My own words" and "title" not in tags
    after = files_below(songs.media)
    assert {rel for rel in before if after[rel] != before[rel]} == {BROKEN}
    nothing = songs.lib.fix_tags({})
    assert (nothing.session_id, nothing.results) == (None, ())
    [unknown] = songs.lib.fix_tags({999: {"artist": "X"}}).results
    assert unknown.state == "skipped" and unknown.file_id == 999


def test_a_cancelled_run_changes_nothing_more(songs: Songs) -> None:
    before = files_below(songs.media)
    edits = {fix.file_id: fix.changes for fix in songs.lib.tag_fix_plan().fixes}
    token = CancelToken()
    token.cancel()
    done = songs.lib.fix_tags(edits, JobContext(token))
    assert (done.state, done.results, done.not_reached) == ("cancelled", (), len(FIXES))
    assert files_below(songs.media) == before
    with pytest.raises(JobCancelled):
        songs.lib.tag_fix_plan(job=JobContext(token))


def test_a_read_only_folder_is_named_not_passed_over(tagged_source: Path, tmp_path: Path) -> None:
    media = tmp_path / "media"
    shutil.copytree(tagged_source, media)
    before = files_below(media)
    with Library.open(tmp_path / "library") as lib:
        lib.add_root(media, read_only=True)
        lib.scan()
        plan = lib.tag_fix_plan()
        [refused] = plan.refused
        assert plan.fixes == () and (refused.path, refused.code) == (media, "root_read_only")
        assert "is read-only, so its tags stay" in refused.message and refused.file_id is None
    assert files_below(media) == before


def test_what_is_needed_to_fix(songs: Songs, tmp_path: Path) -> None:
    before = files_below(songs.media)
    edits = {fix.file_id: fix.changes for fix in songs.lib.tag_fix_plan().fixes}
    with (
        Library.open(tmp_path / "library", write=False) as reader,
        pytest.raises(LibraryError),
    ):
        reader.fix_tags(edits)
    missing = str(tmp_path / "nowhere" / "ffmpeg.exe")
    ffmpeg.configure(missing, missing)
    plan = songs.lib.tag_fix_plan()  # the tags were read before, so the proposals stay
    assert plan.unavailable_reason and len(plan.fixes) == len(FIXES)
    with pytest.raises(ReaderError) as failure:
        songs.lib.fix_tags(edits)
    assert failure.value.kind == "unavailable"
    assert files_below(songs.media) == before and songs.lib.history() == ()
