"""``mediasift import`` on a generated card: dry run, copy, again, undo, JSON, exit codes."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from mediasift import api
from mediasift.api import ExitCode, JobCancelled, Library
from tests.actions.move_kit import everything_below, files_below
from tests.cli.conftest import Cli, norm
from tests.media.tree import Expected, build_tree

TEMPLATE = "{type}/{year}/{name}{ext}"


@pytest.fixture
def card(tmp_path: Path) -> Expected:
    return build_tree(tmp_path / "card")


@pytest.fixture
def photos(tmp_path: Path, card: Expected, cli_run: Cli) -> Path:
    """A scanned library folder that already holds one picture of the card under another name."""
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "kept from last year.jpg").write_bytes(card.media_paths[0].read_bytes())
    (folder / "own.jpg").write_bytes(b"a picture of the library's own")
    cli_run.run("scan", str(folder))
    return folder


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_dry_run_changes_nothing_and_says_what_would_happen(
    cli_run: Cli, card: Expected, photos: Path
) -> None:
    target = photos / "Imported"
    card_before, photos_before = everything_below(card.root), files_below(photos)
    result = cli_run.run("import", str(card.root), str(target), "--template", TEMPLATE)
    assert everything_below(card.root) == card_before
    assert files_below(photos) == photos_before and not target.exists()
    assert "Nothing was changed" in result.stderr
    assert " -> " in result.stdout and "(from " in result.stdout
    assert "in the library already" in result.stdout and "kept from last year.jpg" in result.stdout
    assert "repeat another file of the source" in result.stdout
    assert "new file(s)" in result.stdout and " in all; " in result.stdout
    assert cli_run.doc("history")["sessions"] == []

    document = cli_run.doc("import", str(card.root), str(target), "--template", TEMPLATE)
    assert document["dry_run"] is True and "session" not in document
    plan = document["plan"]
    summary = plan["summary"]
    assert summary["new_files"] == len(plan["files"]) > 0
    assert summary["new_bytes"] == sum(Path(f["source"]).stat().st_size for f in plan["files"])
    assert summary["known"] == len(plan["known"]) >= 1  # the card holds copies of that picture
    assert summary["duplicates_in_source"] == len(plan["duplicates_in_source"]) > 0
    assert {norm(k["match"]) for k in plan["known"]} == {norm(photos / "kept from last year.jpg")}
    assert plan["template"] == TEMPLATE
    for file in plan["files"]:
        assert norm(file["destination"]).startswith(norm(target))
        assert file["date_source"] in {"exif", "container", "filename", "modified"}
    assert everything_below(card.root) == card_before and files_below(photos) == photos_before


def test_import_copies_the_new_files_skips_known_content_and_never_touches_the_source(
    cli_run: Cli, card: Expected, photos: Path
) -> None:
    target = photos / "Imported"
    card_before = everything_below(card.root)
    document = cli_run.doc("import", str(card.root), str(target), "--template", TEMPLATE, "--yes")
    assert document["dry_run"] is False and document["state"] == "done"
    assert document["stopped"] is None and document["not_reached"] == 0
    planned = document["plan"]["files"]
    assert planned and {r["state"] for r in document["results"]} == {"done"}
    for file in planned:
        assert Path(file["destination"]).is_file() and Path(file["source"]).is_file()
        assert digest(Path(file["destination"])) == digest(Path(file["source"]))
    known_content = digest(photos / "kept from last year.jpg")
    assert known_content not in {digest(p) for p in target.rglob("*") if p.is_file()}
    assert everything_below(card.root) == card_before


def test_running_it_again_copies_nothing(cli_run: Cli, card: Expected, photos: Path) -> None:
    target = photos / "Imported"
    cli_run.run("import", str(card.root), str(target), "--template", TEMPLATE, "--yes")
    after_first = files_below(photos)
    again = cli_run.doc("import", str(card.root), str(target), "--template", TEMPLATE, "--yes")
    assert again["plan"]["files"] == [] and again["results"] == []
    assert again["plan"]["summary"]["known"] == len(
        [k for k in again["plan"]["known"] if k["code"] == "in_library"]
    )
    assert files_below(photos) == after_first
    human = cli_run.run("import", str(card.root), str(target), "--template", TEMPLATE)
    assert "0 new file(s)" in human.stdout and "Nothing was changed" not in human.stderr


def test_undo_brings_the_target_back_and_the_source_never_changes(
    cli_run: Cli, card: Expected, photos: Path
) -> None:
    target = photos / "Imported"
    card_before, photos_before = everything_below(card.root), files_below(photos)
    result = cli_run.run("import", str(card.root), str(target), "--template", TEMPLATE, "--yes")
    assert "Copied " in result.stdout and "mediasift undo" in result.stderr
    assert files_below(photos) != photos_before
    assert "import" in cli_run.run("history").stdout

    undone = cli_run.doc("undo")
    assert {r["state"] for r in undone["results"]} == {"done"}
    assert files_below(photos) == photos_before
    assert everything_below(card.root) == card_before
    rescan = cli_run.doc("scan")
    assert (rescan["new"], rescan["missing"]) == (0, 0)


def test_media_types_choose_the_files(cli_run: Cli, card: Expected, photos: Path) -> None:
    target = str(photos / "x")
    video = cli_run.doc("import", str(card.root), target, "--type", "video")["plan"]["files"]
    assert video and {Path(f["source"]).suffix.lower() for f in video} <= {".mp4", ".mov"}
    both = cli_run.doc("import", str(card.root), target, "--type", "video", "--type", "audio")
    assert len(both["plan"]["files"]) > len(video)
    cli_run.run("import", str(card.root), target, "--type", "document", code=ExitCode.USAGE)


def test_a_source_inside_the_library_is_refused(cli_run: Cli, card: Expected, photos: Path) -> None:
    before = files_below(photos)
    result = cli_run.run("import", str(photos), str(photos / "x"), "--yes", code=ExitCode.REFUSED)
    assert "organize" in result.stderr
    document = cli_run.doc("import", str(photos), str(photos / "x"), code=ExitCode.REFUSED)
    assert document["error"]["exit_code"] == int(ExitCode.REFUSED)
    assert files_below(photos) == before


def test_a_target_outside_every_folder_is_refused(
    cli_run: Cli, card: Expected, photos: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    cli_run.run("import", str(card.root), str(elsewhere), "--yes", code=ExitCode.REFUSED)
    assert not elsewhere.exists()


def test_a_library_folder_inside_the_source_is_listed_as_not_walked(
    cli_run: Cli, tmp_path: Path, card: Expected, photos: Path
) -> None:
    nested = tmp_path / "wide"
    nested.mkdir()
    (nested / "new.jpg").write_bytes(b"something new")
    cli_run.run("scan", str(nested))  # a library folder, now below a source that contains it
    plan = cli_run.doc("import", str(tmp_path), str(photos / "x"))["plan"]
    walked_away = [r["path"] for r in plan["not_walked"]]
    assert norm(nested) in {norm(p) for p in walked_away}
    assert plan["summary"]["folders_not_walked"] == len(plan["not_walked"])
    assert "were not looked into" in cli_run.run("import", str(tmp_path), str(photos / "x")).stdout


def test_a_bad_template_is_a_usage_error_with_the_parsers_message(
    cli_run: Cli, card: Expected, photos: Path
) -> None:
    before = files_below(photos)
    result = cli_run.run(
        "import", str(card.root), str(photos / "x"), "--template", "{nonsense}/{name}", code=2
    )
    assert "nonsense" in result.stderr
    document = cli_run.doc(
        "import", str(card.root), str(photos / "x"), "--template", "{year", code=ExitCode.USAGE
    )
    assert document["error"]["message"]
    assert files_below(photos) == before


def test_a_missing_source_is_refused(cli_run: Cli, photos: Path, tmp_path: Path) -> None:
    cli_run.run("import", str(tmp_path / "no card"), str(photos / "x"), code=ExitCode.REFUSED)


def test_a_card_pulled_out_midway_stops_the_import_with_exit_3(
    cli_run: Cli, card: Expected, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = api.import_files

    def pulled(db: Any, items: list[Any], *args: Any, **kwargs: Any) -> Any:
        for item in items:
            item.source.unlink()  # the card is gone after planning, before the first copy
        return real(db, items, *args, **kwargs)

    monkeypatch.setattr(api, "import_files", pulled)
    target = photos / "x"
    before = files_below(photos)
    document = cli_run.doc(
        "import", str(card.root), str(target), "--template", TEMPLATE, "--yes",
        code=ExitCode.PARTIAL,
    )  # fmt: skip
    assert document["results"] and "done" not in {r["state"] for r in document["results"]}
    assert files_below(photos) == before


def test_cancelling_exits_130_and_says_what_to_do(
    cli_run: Cli, card: Expected, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cancelled(self: Library, *args: object, **kwargs: object) -> None:
        raise JobCancelled("cancelled")

    monkeypatch.setattr(Library, "import_files", cancelled)
    result = cli_run.run(
        "import", str(card.root), str(photos / "x"), "--yes", code=ExitCode.CANCELLED
    )
    assert "mediasift undo" in result.stderr
    document = cli_run.doc("import", str(card.root), str(photos / "x"), "--yes", code=130)
    assert document["cancelled"] is True
