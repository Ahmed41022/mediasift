"""``mediasift tags --fix``: the dry run, picking, applying, and undo and history in own words."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from mediasift.core import ffmpeg
from tests.actions.move_kit import everything_below, files_below
from tests.cli.conftest import Cli
from tests.media.audio import requires_ffmpeg
from tests.media.tag_library import (
    BOTH,
    BROKEN,
    FAIRUZ,
    FIXES,
    GARBLED,
    LOSSY_TAGS,
    SHOUTED,
)

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]


@pytest.fixture
def media(cli_run: Cli, tagged_source: Path, tmp_path: Path) -> Path:
    shutil.copytree(tagged_source, tmp_path / "media")
    cli_run.run("scan", str(tmp_path / "media"))
    return tmp_path / "media"


def proposals(document: dict[str, Any], media: Path) -> dict[str, dict[str, Any]]:
    files = document["plan"]["files"]
    return {Path(f["path"]).relative_to(media).as_posix(): f for f in files}


def test_the_dry_run_shows_old_beside_new_with_reasons(cli_run: Cli, media: Path) -> None:
    before = everything_below(media)
    result = cli_run.run("tags", "--fix")
    text = result.stdout
    words = "the text was read in the wrong character set"
    assert f'artist: "{GARBLED}" -> "{FAIRUZ}"  (encoding: {words})' in text
    spelled = "(spelling: other files write the same name this way)"
    assert f'artist: "BJÖRK" -> "Björk"  {spelled}' in text
    assert (
        "1 file(s) or folder(s) cannot be fixed:" in text and "Plain.wav cannot be changed" in text
    )
    assert "The tags of 4 file(s) would be fixed; 1 refused." in text
    assert "the one chosen is a guess" in result.stderr
    assert "(tags_lost, unsupported): that shows only when a copy is made" in result.stderr
    assert "Nothing was changed. Run again with --yes" in result.stderr
    document = cli_run.doc("tags", "--fix")
    assert document["dry_run"] is True and set(proposals(document, media)) == set(FIXES)
    [change] = proposals(document, media)[BROKEN]["changes"]
    assert change == {
        "tag": "artist",
        "before": GARBLED,
        "after": FAIRUZ,
        "reason": "encoding",
    }
    assert everything_below(media) == before


def test_yes_fixes_and_undo_and_history_say_so(cli_run: Cli, media: Path) -> None:
    before = files_below(media)
    result = cli_run.run("tags", "--fix", "--yes", code=3)  # one file is refused when tried
    assert "Fixed the tags of 3 of 4 files (session 1)." in result.stdout
    assert "Plain.wav cannot be changed" in result.stdout
    told = result.stdout + result.stderr
    assert Path(LOSSY_TAGS).name in told and "tags_lost" in told
    assert "`mediasift undo` brings them back" in result.stderr
    changed = files_below(media)
    assert {rel for rel in before if changed[rel] != before[rel]} == {BROKEN, SHOUTED, BOTH}
    assert "tag fix" in cli_run.run("history").stdout

    undone = cli_run.run("undo").stdout
    assert "Put the old tags back in 3 of 3 files of session 1." in undone
    assert "Restored" not in undone
    now = files_below(media)
    assert {rel: now[rel] for rel in before} == before


def test_picking_by_reason_and_by_file(cli_run: Cli, media: Path) -> None:
    before = files_below(media)
    ids = {rel: f["id"] for rel, f in proposals(cli_run.doc("tags", "--fix"), media).items()}
    encoding = cli_run.doc("tags", "--fix", "--only", "encoding")
    assert set(proposals(encoding, media)) == {BROKEN, BOTH}
    assert f"[{ids[SHOUTED]}] " in cli_run.run("tags", "--fix", "--only", "spelling").stdout
    applied = cli_run.doc("tags", "--fix", "--file", str(ids[SHOUTED]), "--apply")
    assert (applied["dry_run"], applied["state"], applied["session"]) == (False, "done", 1)
    assert [r["state"] for r in applied["results"]] == ["done"]
    after = files_below(media)
    assert {rel for rel in before if after[rel] != before[rel]} == {SHOUTED}
    assert cli_run.doc("undo")["undone_kind"] == "retag"


def test_wrong_options_change_nothing(cli_run: Cli, media: Path) -> None:
    before = everything_below(media)
    result = cli_run.run("tags", "--fix", "--file", "999", "--yes", code=2)
    assert "no tag fix is proposed for file 999" in result.stderr
    for options in (["--yes"], ["--apply"], ["--only", "encoding"], ["--file", "1"]):
        assert "go with --fix" in cli_run.run("tags", *options, code=2).stderr
    assert everything_below(media) == before


def test_without_ffmpeg_nothing_is_fixed(
    cli_run: Cli, media: Path, libdir: Path, tmp_path: Path
) -> None:
    cli_run.run("tags")  # reads the tags while ffmpeg is there
    before = everything_below(media)
    missing = (tmp_path / "nowhere" / "ffmpeg.exe").as_posix()
    config = f'[tools]\nffmpeg = "{missing}"\nffprobe = "{missing}"\n'
    (libdir / "config.toml").write_text(config, encoding="utf-8")
    try:
        dry = cli_run.run("tags", "--fix")
        assert "Install ffmpeg" in dry.stderr and "4 file(s) would be fixed" in dry.stdout
        failed = cli_run.run("tags", "--fix", "--yes", code=1)
        assert "ffmpeg was not found" in failed.stderr
    finally:
        ffmpeg.configure()
    assert everything_below(media) == before
