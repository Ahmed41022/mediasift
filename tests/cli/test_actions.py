"""``review``, ``apply``, ``undo``, ``history``, ``similar``, ``bursts`` on generated libraries."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path

import pytest

from mediasift.api import ExitCode
from tests.cli.conftest import Cli, norm
from tests.media.images import VARIANTS, build_exif, save_jpeg, scene, similar_scene
from tests.media.tree import Expected

QUARANTINE = ".mediasift-quarantine"

Snapshot = dict[str, tuple[str, int]]


def snapshot(root: Path) -> Snapshot:
    """Every file below ``root`` but the quarantine: content hash and modified time."""
    found: Snapshot = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != QUARANTINE]
        for name in files:
            path = Path(folder, name)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            found[str(path.relative_to(root))] = (digest, path.stat().st_mtime_ns)
    return found


def planned(cli_run: Cli) -> dict[str, dict[str, object]]:
    document = cli_run.doc("apply")
    assert document["dry_run"] is True
    return {norm(f["path"]): f for f in document["plan"]["files"]}


@pytest.fixture
def reviewed(cli_run: Cli, scanned: Expected) -> Expected:
    cli_run.run("dupes")
    cli_run.run("review", "--auto")
    return scanned


def test_dry_run_apply_changes_nothing(cli_run: Cli, reviewed: Expected) -> None:
    before = snapshot(reviewed.root)
    document = cli_run.doc("apply")
    files = document["plan"]["files"]
    # One file of every group stays; hard links free nothing and are not planned.
    assert len(files) == sum(len(g.paths) - 1 for g in reviewed.duplicate_groups)
    assert document["plan"]["bytes_freed"] == reviewed.reclaimable_bytes
    human = cli_run.run("apply")
    assert "Nothing was changed" in human.stderr
    assert snapshot(reviewed.root) == before
    assert cli_run.doc("history")["sessions"] == []


def test_after_an_apply_the_lists_say_that_nothing_is_left(
    cli_run: Cli, reviewed: Expected
) -> None:
    before = cli_run.doc("review", "--all")["groups"]
    cli_run.doc("apply", "--yes")
    assert cli_run.doc("review", "--all")["groups"] == []
    assert "Nothing left here" in cli_run.run("review").stderr
    stats = cli_run.doc("stats")
    assert (stats["duplicate_groups"], stats["reclaimable_bytes"]) == (0, 0)
    plan = cli_run.doc("apply")["plan"]
    assert (plan["files"], plan["warnings"]) == ([], [])
    gone = str(before[0]["id"])
    refused = cli_run.run("review", "--set", gone, str(before[0]["files"][0]["id"]), "keep", code=1)
    assert f"group {gone} is not shown now" in refused.stderr
    cli_run.doc("undo")
    assert cli_run.doc("review", "--all")["groups"] == before
    assert "Nothing left here" not in cli_run.run("review").stderr


def test_undo_after_apply_restores_the_tree(cli_run: Cli, reviewed: Expected) -> None:
    before = snapshot(reviewed.root)
    document = cli_run.doc("apply", "--yes")
    assert document["state"] == "done"
    assert {r["state"] for r in document["results"]} == {"done"}
    assert document["bytes_freed"] == reviewed.reclaimable_bytes
    after = snapshot(reviewed.root)
    assert len(after) == len(before) - len(document["results"])
    for group in reviewed.duplicate_groups:  # one copy of every group is still there
        assert any(str(p.relative_to(reviewed.root)) in after for p in group.paths)
    (session,) = cli_run.doc("history")["sessions"]
    assert (session["kind"], session["state"]) == ("remove", "done")
    undone = cli_run.doc("undo")
    assert {r["state"] for r in undone["results"]} == {"done"}
    assert snapshot(reviewed.root) == before
    rescan = cli_run.doc("scan")
    assert (rescan["new"], rescan["missing"]) == (0, 0)
    # Nothing is left to undo.
    refused = cli_run.run("undo", code=ExitCode.REFUSED)
    assert "error" in refused.stderr


def test_changed_since_scan_is_left_alone(cli_run: Cli, reviewed: Expected) -> None:
    victim = Path(next(iter(planned(cli_run))))
    victim.write_bytes(b"edited after the scan")
    document = cli_run.doc("apply", "--yes", code=ExitCode.PARTIAL)
    (result,) = [r for r in document["results"] if norm(r["path"]) == norm(victim)]
    assert (result["state"], result["code"]) == ("skipped", "changed")
    assert victim.read_bytes() == b"edited after the scan"


@pytest.mark.skipif(sys.platform != "win32" and os.geteuid() == 0, reason="root ignores modes")
def test_read_only_file_is_left_alone(cli_run: Cli, reviewed: Expected) -> None:
    victim = Path(next(iter(planned(cli_run))))
    content = victim.read_bytes()
    victim.chmod(stat.S_IREAD)
    try:
        document = cli_run.doc("apply", "--yes", code=ExitCode.PARTIAL)
        (result,) = [r for r in document["results"] if norm(r["path"]) == norm(victim)]
        assert result["state"] == "skipped"
        assert result["code"] == "file_read_only"
        assert victim.read_bytes() == content
    finally:
        victim.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_read_only_root_is_matched_but_never_touched(
    cli_run: Cli, tree: Expected, tmp_path: Path
) -> None:
    cli_run.run("roots", "add", "--read-only", str(tree.root))
    cli_run.run("scan")
    cli_run.run("dupes")
    cli_run.run("review", "--auto")
    before = snapshot(tree.root)
    document = cli_run.doc("apply", "--yes")
    assert document["plan"]["files"] == []
    assert snapshot(tree.root) == before


def test_your_decision_wins_over_the_suggestion(cli_run: Cli, reviewed: Expected) -> None:
    group = cli_run.doc("review")["groups"][0]
    keeper = next(f for f in group["files"] if f["decision"] == "keep")
    other = next(f for f in group["files"] if f["decision"] == "remove")
    cli_run.run(
        "review",
        "--set", str(group["id"]), str(keeper["id"]), "remove",
        "--set", str(group["id"]), str(other["id"]), "keep",
    )  # fmt: skip
    cli_run.run("review", "--auto")  # suggestions run again; the user's stay
    files = {f["id"]: f for f in cli_run.doc("review")["groups"][0]["files"]}
    assert (files[keeper["id"]]["decision"], files[keeper["id"]]["decided_by"]) == (
        "remove",
        "user",
    )
    assert files[other["id"]]["decision"] == "keep"
    plan = planned(cli_run)
    assert norm(keeper["path"]) in plan and norm(other["path"]) not in plan
    cli_run.run("review", "--forget", str(group["id"]), "--auto")
    files = {f["id"]: f for f in cli_run.doc("review")["groups"][0]["files"]}
    assert files[keeper["id"]]["decided_by"] == "auto"


def test_bad_decisions_are_usage_errors(cli_run: Cli, reviewed: Expected) -> None:
    group = cli_run.doc("review")["groups"][0]
    file_id = str(group["files"][0]["id"])
    cli_run.run("review", "--set", str(group["id"]), file_id, "maybe", code=ExitCode.USAGE)
    cli_run.run("review", "--set", "x", file_id, "keep", code=ExitCode.USAGE)


def test_a_group_with_nothing_kept_is_refused(cli_run: Cli, reviewed: Expected) -> None:
    group = cli_run.doc("review")["groups"][0]
    for member in group["files"]:
        cli_run.run("review", "--set", str(group["id"]), str(member["id"]), "remove")
    document = cli_run.doc("apply")
    assert group["id"] in document["plan"]["refused_groups"]
    assert all(f["group"] != group["id"] for f in document["plan"]["files"])


def _pictures(folder: Path) -> None:
    for seed in (11, 12):
        original = scene(seed, (480, 360))
        exif = build_exif(make="Acme", model="Snap 5")
        save_jpeg(original, folder / "DCIM" / f"IMG_{seed}.jpg", quality=92, exif=exif)
        for name in ("whatsapp", "resize_50"):
            variant = VARIANTS[name](original)
            target = folder / "WhatsApp" / f"IMG-{seed}-{name}{variant.ext}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(variant.data)


def test_similar_pictures_keep_the_original(cli_run: Cli, tmp_path: Path) -> None:
    folder = tmp_path / "pics"
    _pictures(folder)
    cli_run.run("scan", str(folder))
    found = cli_run.doc("similar")
    assert found["similar"]["groups"] == 2
    cli_run.run("review", "--kind", "similar", "--auto")
    for group in cli_run.doc("review", "--kind", "similar")["groups"]:
        (kept,) = [f for f in group["files"] if f["decision"] == "keep"]
        assert "DCIM" in kept["path"]
    before = snapshot(folder)
    plan = cli_run.doc("apply", "--kind", "similar")["plan"]
    assert len(plan["files"]) == 4 and all("WhatsApp" in f["path"] for f in plan["files"])
    cli_run.run("apply", "--kind", "similar", "--yes")
    assert all("DCIM" in name for name in snapshot(folder))
    cli_run.run("undo")
    assert snapshot(folder) == before
    report = tmp_path / "similar.html"
    cli_run.run("report", "--kind", "similar", "--html", str(report))
    assert "WhatsApp" in report.read_text(encoding="utf-8")


def test_bursts_are_never_removed_automatically(cli_run: Cli, tmp_path: Path) -> None:
    from datetime import datetime, timedelta

    folder = tmp_path / "burst"
    start = datetime(2024, 7, 1, 18, 30)
    for n in range(3):
        image = scene(21, (320, 240)) if n == 0 else similar_scene(21, 2 * n, (320, 240))
        exif = build_exif(taken=start + timedelta(seconds=n), make="Acme", model="Snap 5")
        save_jpeg(image, folder / f"IMG_{n}.jpg", exif=exif)
    cli_run.run("scan", str(folder))
    assert cli_run.doc("bursts")["bursts"]["groups"] == 1
    cli_run.run("review", "--kind", "burst", "--auto")
    (group,) = cli_run.doc("review", "--kind", "burst")["groups"]
    assert sorted(f["decision"] for f in group["files"]) == ["keep", "undecided", "undecided"]
    assert cli_run.doc("apply", "--kind", "burst")["plan"]["files"] == []


def test_report_before_similar_is_refused(cli_run: Cli, scanned: Expected, tmp_path: Path) -> None:
    result = cli_run.run(
        "report", "--kind", "similar", "--csv", str(tmp_path / "r.csv"), code=ExitCode.FAILURE
    )
    assert "mediasift similar" in result.stderr


def test_human_output(cli_run: Cli, reviewed: Expected) -> None:
    review = cli_run.run("review")
    assert "KEEP" in review.stdout and "remove" in review.stdout and "kept:" in review.stdout
    applied = cli_run.run("apply", "--yes")
    assert "Moved" in applied.stdout and "mediasift undo" in applied.stderr
    history = cli_run.run("history")
    assert "remove" in history.stdout and "done" in history.stdout
    assert "Restored" in cli_run.run("undo").stdout
