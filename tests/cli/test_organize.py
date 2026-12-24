"""``organize`` and ``dates`` on generated libraries: dry run, move, undo, refusals, exit codes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from mediasift.api import ExitCode, JobCancelled, Library
from tests.actions.move_kit import everything_below, files_below
from tests.cli.conftest import Cli, norm
from tests.media.images import build_exif, save_jpeg, scene
from tests.media.tree import Expected

NFD_NAME = "café.jpg"  # "café" in decomposed form: the template normalizes it


@pytest.fixture
def dated(tmp_path: Path, cli_run: Cli) -> Path:
    """A small library of pictures with known dates, scanned."""
    root = tmp_path / "photos"
    picture = scene(1)
    taken = {
        "IMG_0001.jpg": datetime(2021, 3, 4, 10, 11, 12),
        # The name says 1 January 2020, the camera says 6 May 2021: a conflict.
        "IMG_20200101_000000.jpg": datetime(2021, 5, 6, 7, 8, 9),
        NFD_NAME: datetime(2022, 2, 2, 2, 2, 2),
        "2021/in place.jpg": datetime(2021, 9, 9, 9, 9, 9),
    }
    for name, when in taken.items():
        save_jpeg(picture, root / name, exif=build_exif(taken=when))
    cli_run.run("scan", str(root))
    return root


def test_dry_run_changes_nothing_and_says_what_would_happen(
    cli_run: Cli, scanned: Expected
) -> None:
    before = everything_below(scanned.root)
    target = scanned.root / "Sorted"
    result = cli_run.run("organize", str(target))
    assert everything_below(scanned.root) == before
    assert not target.exists()
    assert "Nothing was changed" in result.stderr
    assert " -> " in result.stdout and "would move into" in result.stdout
    assert cli_run.doc("history")["sessions"] == []

    document = cli_run.doc("organize", str(target))
    assert document["dry_run"] is True and "session" not in document
    plan = document["plan"]
    assert plan["summary"]["files"] == len(plan["files"]) - plan["summary"]["in_place"]
    assert plan["summary"]["refused"] == len(plan["refused"])
    assert plan["summary"]["folders"] >= 1
    assert plan["template"].startswith("{year}/{month:02}")
    for file in plan["files"]:
        assert norm(file["destination"]).startswith(norm(target))
        assert file["date_source"] in {"exif", "container", "filename", "modified"}
    assert everything_below(scanned.root) == before


def test_organize_then_undo_is_the_identity(cli_run: Cli, scanned: Expected) -> None:
    before = files_below(scanned.root)
    target = scanned.root / "Sorted"
    document = cli_run.doc("organize", str(target), "--yes")
    assert document["dry_run"] is False and document["state"] == "done"
    moved = document["plan"]["summary"]["files"]
    assert moved > 0 and {r["state"] for r in document["results"]} == {"done"}
    after = files_below(scanned.root)
    assert after != before
    for file in document["plan"]["files"]:
        assert Path(file["destination"]).exists() and not Path(file["path"]).exists()
    # The same content is still there, and nothing was lost or overwritten.
    assert sorted(v[0] for v in after.values()) == sorted(v[0] for v in before.values())

    human = cli_run.run("history").stdout
    assert "organize" in human
    undone = cli_run.doc("undo")
    assert {r["state"] for r in undone["results"]} == {"done"}
    assert files_below(scanned.root) == before
    assert not [p for p in target.rglob("*") if p.is_file()]
    rescan = cli_run.doc("scan")
    assert (rescan["new"], rescan["missing"]) == (0, 0)


def test_the_human_outcome_says_how_to_undo(cli_run: Cli, scanned: Expected) -> None:
    result = cli_run.run("organize", str(scanned.root / "Sorted"), "--yes")
    assert "Moved " in result.stdout and "mediasift undo" in result.stderr


def test_conflicts_name_changes_and_files_in_place_are_marked(cli_run: Cli, dated: Path) -> None:
    template = "{year}/{name}{ext}"
    human = cli_run.run("organize", str(dated), "--template", template).stdout
    assert "CONFLICT" in human and "2020-01-01" in human
    assert "NAME CHANGED" in human
    assert "1 file is in place already" in human

    plan = cli_run.doc("organize", str(dated), "--template", template)["plan"]
    by_name = {Path(f["path"]).name: f for f in plan["files"]}
    assert by_name["IMG_0001.jpg"]["date"] == "2021-03-04 10:11:12"
    assert by_name["IMG_0001.jpg"]["date_source"] == "exif"
    assert by_name["IMG_20200101_000000.jpg"]["date_conflict"]
    assert by_name["IMG_20200101_000000.jpg"]["date"] == "2021-05-06 07:08:09"
    assert by_name[NFD_NAME]["changes"]
    assert by_name["in place.jpg"]["in_place"] is True
    assert plan["summary"] == {"files": 3, "in_place": 1, "folders": 2, "refused": 0}


def test_media_type_and_root_filters(cli_run: Cli, scanned: Expected) -> None:
    target = str(scanned.root / "Sorted")
    audio = cli_run.doc("organize", target, "--type", "audio")["plan"]["files"]
    assert audio and {Path(f["path"]).suffix.lower() for f in audio} <= {".mp3", ".m4a"}
    both = cli_run.doc("organize", target, "--type", "audio", "--type", "video")["plan"]["files"]
    assert len(both) > len(audio)
    unknown = cli_run.doc("organize", target, "--root", "99", code=ExitCode.FAILURE)
    assert unknown["error"]["exit_code"] == int(ExitCode.FAILURE)
    cli_run.run("organize", target, "--type", "document", code=ExitCode.USAGE)


def test_a_target_outside_every_folder_is_refused(
    cli_run: Cli, scanned: Expected, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    result = cli_run.run("organize", str(elsewhere), "--yes", code=ExitCode.REFUSED)
    assert "error" in result.stderr and not elsewhere.exists()
    document = cli_run.doc("organize", str(elsewhere), code=ExitCode.REFUSED)
    assert document["error"]["exit_code"] == int(ExitCode.REFUSED)


def test_a_bad_template_is_a_usage_error_with_the_parsers_message(
    cli_run: Cli, scanned: Expected
) -> None:
    before = everything_below(scanned.root)
    result = cli_run.run(
        "organize", str(scanned.root / "Sorted"), "--template", "{nonsense}/{name}", code=2
    )
    assert "nonsense" in result.stderr
    document = cli_run.doc(
        "organize", str(scanned.root / "Sorted"), "--template", "{year", code=ExitCode.USAGE
    )
    assert document["error"]["message"]
    assert everything_below(scanned.root) == before


def test_a_file_that_changed_since_the_scan_is_left_alone_with_exit_3(
    cli_run: Cli, dated: Path
) -> None:
    changed = dated / "IMG_0001.jpg"
    changed.write_bytes(changed.read_bytes() + b"\0")
    document = cli_run.doc("organize", str(dated), "--yes", code=ExitCode.PARTIAL)
    states = [r["state"] for r in document["results"]]
    assert states.count("done") == len(states) - 1 and "skipped" in states
    assert changed.exists()


def test_cancelling_exits_130_and_says_what_to_do(
    cli_run: Cli, scanned: Expected, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cancelled(self: Library, *args: object, **kwargs: object) -> None:
        raise JobCancelled("cancelled")

    monkeypatch.setattr(Library, "organize", cancelled)
    result = cli_run.run("organize", str(scanned.root / "Sorted"), "--yes", code=ExitCode.CANCELLED)
    assert "mediasift undo" in result.stderr
    document = cli_run.doc("organize", str(scanned.root / "Sorted"), "--yes", code=130)
    assert document["cancelled"] is True


# --- dates ----------------------------------------------------------------------------


def test_dates_show_the_date_its_source_and_conflicts(cli_run: Cli, dated: Path) -> None:
    first, conflict = dated / "IMG_0001.jpg", dated / "IMG_20200101_000000.jpg"
    document = cli_run.doc("dates", str(first), str(conflict))
    one, two = document["files"]
    assert (one["date"], one["date_source"], one["date_conflict"]) == (
        "2021-03-04 10:11:12",
        "exif",
        None,
    )
    assert two["date"] == "2021-05-06 07:08:09" and "2020-01-01" in two["date_conflict"]
    human = cli_run.run("dates", str(first), str(conflict)).stdout
    assert "2021-03-04 10:11:12 (from exif)" in human and "CONFLICT" in human


def test_dates_of_a_file_the_library_does_not_know(
    cli_run: Cli, dated: Path, tmp_path: Path
) -> None:
    stranger = tmp_path / "stranger.jpg"
    save_jpeg(scene(2), stranger)
    unscanned = dated / "new.jpg"
    save_jpeg(scene(3), unscanned)
    document = cli_run.doc("dates", str(stranger), str(unscanned), code=ExitCode.PARTIAL)
    assert all("error" in answer for answer in document["files"])
    assert "no date" in cli_run.run("dates", str(stranger), code=ExitCode.PARTIAL).stdout
    cli_run.run("dates", code=ExitCode.USAGE)
