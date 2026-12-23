"""``mediasift rules``, and ``review --explain`` with every reason."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mediasift import api
from mediasift.api import FileExplanation, RuleEffect
from mediasift.cli.review import rule_lines
from tests.cli.conftest import Cli
from tests.media.images import save_jpeg, scene

BIG, SMALL = "WhatsApp Images/صورة.jpg", "Camera/IMG_0001.jpg"
ARABIC = "صور العائلة"


@pytest.fixture
def media(tmp_path: Path) -> Path:
    """One picture: the full one in a folder of copies, a small one in the camera's."""
    folder, picture = tmp_path / "media", scene(3, (480, 360))
    for name in (BIG, SMALL):
        (folder / name).parent.mkdir(parents=True)
    save_jpeg(picture, folder / BIG, quality=92)
    save_jpeg(picture.resize((240, 180)), folder / SMALL, quality=80)
    return folder


@pytest.fixture
def suggested(cli_run: Cli, media: Path) -> Path:
    cli_run.run("scan", str(media))
    cli_run.run("similar", "--threshold", "loose")
    cli_run.run("review", "--kind", "similar", "--auto")
    return media


def keeper(cli_run: Cli, media: Path) -> str:
    group = cli_run.doc("review", "--kind", "similar")["groups"][0]
    kept = next(f for f in group["files"] if f["decision"] == "keep")
    return Path(kept["path"]).relative_to(media).as_posix()


def rule_set(cli_run: Cli, *args: str) -> dict[str, Any]:
    (found,) = cli_run.doc("rules", *args)["rule_sets"]
    return dict(found)


# --------------------------------------------------------------------------- showing


def test_every_kind_is_listed_in_short_and_one_in_full(cli_run: Cli, suggested: Path) -> None:
    short = cli_run.run("rules").stdout.splitlines()
    assert len(short) == len(api.KINDS)
    assert "Similar pictures (--kind similar_image): built-in rules" in short
    assert "Clips of longer videos (--kind video_clip): nothing to change" in short

    text = cli_run.run("rules", "--kind", "videos").stdout
    order = ["read_only", "sound_track", "video_resolution", "bitrate", "avoid_folder", "name"]
    places = [text.index(f"\n  {code} ") for code in order]
    assert places == sorted(places)
    assert "Why: a file there cannot be removed anyway" in text
    assert "Preferred folders: DCIM, Camera" in text and "WhatsApp*" in text
    assert "Folders set here win over [keeper] in config.toml" in text

    clips = cli_run.run("rules", "--kind", "clips").stdout
    assert "no rule can change anything here" in clips
    assert "Why: the other files are parts of the longest video" in clips


def test_json_has_everything_a_window_needs(cli_run: Cli, suggested: Path) -> None:
    document = cli_run.doc("rules")
    assert document["saved"] is False
    assert [s["kind"] for s in document["rule_sets"]] == list(api.KINDS)
    rule = next(r for r in rule_set(cli_run, "--kind", "videos")["rules"] if r["code"] == "colour")
    assert rule["title"] == "HDR and 10-bit colour" and rule["cost"].endswith(".")
    assert rule["levels"] == ["off", "normal", "first"] and rule["ordered"] and not rule["fixed"]
    assert rule["level"] == rule["built_in_level"] == "normal"


def test_folders_say_where_they_come_from(cli_run: Cli, suggested: Path) -> None:
    config = '[keeper]\nprefer_folders = ["Best", "Family"]\n'
    (cli_run.library / "config.toml").write_text(config, encoding="utf-8")
    args = ("rules", "--kind", "exact", "--prefer", ARABIC, "--avoid", "family")
    text = cli_run.run(*args, "--neutral", "Cache").stdout
    assert f"Preferred folders: Best (config.toml), {ARABIC} (yours)\n" in text
    assert "Thumbnails, .thumbnails, family (yours)\n" in text
    assert "On neither list any more: Cache (yours)" in text


# --------------------------------------------------------------------------- changing


def test_changing_rules_changes_suggestions_only_when_asked_again(
    cli_run: Cli, suggested: Path
) -> None:
    assert keeper(cli_run, suggested) == BIG
    result = cli_run.run("rules", "--kind", "similar", "--folders-first", "--set", "name=high")
    assert "Similar pictures (similar_image): changed by you" in result.stdout
    assert "Your folders come before quality: yes" in result.stdout
    assert "mediasift review --kind similar_image --auto" in result.stderr
    assert keeper(cli_run, suggested) == BIG

    cli_run.run("review", "--kind", "similar", "--auto")
    assert keeper(cli_run, suggested) == SMALL
    assert "changed: name=high, folders first" in cli_run.run("rules").stdout

    cli_run.run("rules", "--kind", "similar", "--quality-first")
    left = rule_set(cli_run, "--kind", "similar")
    assert not left["folders_first"] and left["changed"]
    result = cli_run.run("rules", "--reset")
    assert "changed" not in result.stdout and "review --auto" in result.stderr
    cli_run.run("review", "--kind", "similar", "--auto")
    assert keeper(cli_run, suggested) == BIG


def test_the_users_decision_survives_other_rules(cli_run: Cli, suggested: Path) -> None:
    group = cli_run.doc("review", "--kind", "similar")["groups"][0]
    big = next(f for f in group["files"] if "WhatsApp" in f["path"])
    cli_run.run("review", "--kind", "similar", "--set", str(group["id"]), str(big["id"]), "keep")
    cli_run.run("rules", "--kind", "similar", "--folders-first")
    preview = cli_run.doc("rules", "--kind", "similar", "--preview")["preview"]
    assert (preview["changed"], preview["yours"]) == (0, 1)
    cli_run.run("review", "--kind", "similar", "--auto")
    assert keeper(cli_run, suggested) == BIG


def test_a_preview_saves_nothing(cli_run: Cli, suggested: Path) -> None:
    args = ("--kind", "similar", "--folders-first", "--preview")
    before = cli_run.doc("review", "--kind", "similar")
    text = cli_run.run("rules", *args).stdout
    assert text.startswith("1 of 1 groups would keep another file.")
    lines = [line.split() for line in text.splitlines()]
    assert (
        next(line[0] for line in lines if any(part.endswith("صورة.jpg") for part in line)) == "now"
    )
    then = next(line for line in text.splitlines() if "then" in line.split())
    assert "IMG_0001.jpg" in then  # the folder of the test may have a space in its name
    document = cli_run.doc("rules", *args)
    assert document["saved"] is False
    (example,) = document["preview"]["examples"]
    assert Path(example["now"]["path"]) == suggested / BIG
    assert Path(example["then"]["path"]) == suggested / SMALL
    assert example["why"].startswith("kept: not in a folder of copies, in Camera")
    assert not (cli_run.library / "rules.json").exists()
    assert cli_run.doc("review", "--kind", "similar") == before


@pytest.mark.parametrize(
    ("args", "problem"),
    [
        (("--set", "name=off"), "with --kind"),
        (("--preview",), "with --kind"),
        (("--kind", "exact", "--set", "name"), "is not RULE=LEVEL"),
        (("--kind", "exact", "--set", "name=off", "--set", "NAME=low"), "given twice"),
        (("--kind", "exact", "--set", "name=9"), "can be off, low, normal, high"),
        (("--kind", "exact", "--set", "lossless=off"), "no rule 'lossless'"),
        (("--kind", "exact", "--set", "read_only=off"), "cannot be changed"),
        (("--kind", "clips", "--set", "duration=off"), "are fixed"),
        (("--kind", "exact", "--prefer", "a", "--avoid", "a"), "two lists"),
        (("--kind", "exact", "--prefer", "a", "--avoid", "A/"), "given twice"),
    ],
)
def test_wrong_use_exits_with_2_and_saves_nothing(
    cli_run: Cli, suggested: Path, args: tuple[str, ...], problem: str
) -> None:
    assert problem in cli_run.run("rules", *args, code=2).stderr
    assert not (cli_run.library / "rules.json").exists()


def test_a_damaged_file_stops_the_suggestion_and_says_how_to_go_on(
    cli_run: Cli, suggested: Path
) -> None:
    rules = cli_run.library / "rules.json"
    rules.write_text('{"format": 1, "kinds": {', encoding="utf-8")
    message = cli_run.run("review", "--kind", "similar", "--auto", code=2).stderr
    assert "rules.json" in message and '"mediasift rules --reset"' in message
    cli_run.run("review", "--kind", "similar")  # looking is always possible
    cli_run.run("rules", "--reset")
    cli_run.run("review", "--kind", "similar", "--auto")

    rules.write_text('{"format": 2}', encoding="utf-8")
    assert "newer version" in cli_run.run("rules", "--reset", code=2).stderr
    assert json.loads(rules.read_text(encoding="utf-8")) == {"format": 2}


# --------------------------------------------------------------------------- explaining


def _block(text: str, name: str) -> list[str]:
    """The lines about one file. Two spaces follow its path, but not its name in a reason."""
    lines = [line.strip() for line in text.splitlines()]
    start = next(i for i, line in enumerate(lines) if f"{name}  " in line)
    rest = lines[start + 1 :]
    end = next((i for i, line in enumerate(rest) if line.startswith(("KEEP", "remove"))), len(rest))
    return [lines[start], *rest[:end]]


def test_review_explains_with_every_reason(cli_run: Cli, suggested: Path) -> None:
    text = cli_run.run("review", "--kind", "similar", "--explain").stdout
    big, small = _block(text, "صورة.jpg"), _block(text, "IMG_0001.jpg")
    big_id, small_id = (block[0].split("]")[0].split()[-1] + "]" for block in (big, small))
    assert big[2].startswith(f"this file is ranked above {small_id} by: ")
    assert "higher resolution (480×360)" in big[2]
    # More than the three reasons that are stored with the suggestion.
    better = ("higher resolution", "sharper", "less compressed", "more detail stored per pixel")
    assert all(reason in " ".join(big[2:]) for reason in better)
    against = "not in a folder of copies, in Camera, original camera name"
    assert big[-1].startswith(f"for {small_id}: ") and against in big[-1]
    assert small[2].startswith(f"{big_id} is ranked above this file by: ")
    assert small[-1] == big[-1].replace(small_id, "this file")
    assert "--auto suggests anew" not in text

    without = cli_run.run("review", "--kind", "similar").stdout
    assert "ranked above" not in without

    cli_run.run("rules", "--kind", "similar", "--folders-first")
    after = cli_run.run("review", "--kind", "similar", "--explain").stdout
    assert "--auto suggests anew" in after and "ranked above" not in after


def test_the_explanation_in_json(cli_run: Cli, suggested: Path) -> None:
    assert "rules" not in cli_run.doc("review", "--kind", "similar")["groups"][0]["files"][0]
    group = cli_run.doc("review", "--kind", "similar", "--explain")["groups"][0]
    by_id = {f["id"]: f["rules"] for f in group["files"]}
    (kept,) = [f["id"] for f in group["files"] if f["decision"] == "keep"]
    (other,) = set(by_id) - {kept}
    assert by_id[kept]["keeper"] and by_id[kept]["compared_with"] == other
    assert by_id[other]["compared_with"] == kept and not by_id[other]["outdated"]
    found = {rule["code"]: rule for rule in by_id[other]["apart"]}
    # Which rule decides is not the point here: it speaks for the kept file, and says why.
    decided = [rule for rule in found.values() if rule["decided"]]
    assert decided and not any(rule["ahead"] for rule in decided)
    assert "higher resolution (480×360)" in decided[0]["reason"]
    assert found["prefer_folder"]["ahead"] and found["prefer_folder"]["reason"] == "in Camera"
    assert all(0 <= rule["counted"] <= 1 for rule in found.values())


def explained(*rules: RuleEffect, keeper: bool = True, other: int | None = 2) -> list[str]:
    path = Path("/a.jpg")
    return rule_lines(FileExplanation(1, path, "keep", "auto", "", keeper, other, rules, False))


def test_the_lines_of_an_explanation() -> None:
    size = RuleEffect("size", "Picture size", True, "larger (4×3), sharper", 1.0, True)
    same = RuleEffect("sharp", "Sharpness", True, "sharper", 0.0, False)
    silent = RuleEffect("tags", "Tags and cover", True, "", 0.0, False)
    date = RuleEffect("date", "Date", False, "older file", 0.0, False)
    assert explained(size, same, silent, date) == [
        "this file is ranked above [2] by: larger (4×3), sharper",
        "also for this file: Tags and cover",
        "for [2]: older file",
    ]
    # Kept for another reason than the rules, which the stored reason gives.
    assert explained(date, keeper=False) == ["for [2]: older file"]
    assert explained() == ["no rule tells this file from [2]"]
    assert explained(other=None) == []
