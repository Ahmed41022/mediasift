"""``mediasift doctor``."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from mediasift.api import PartInfo
from mediasift.core import installation
from tests.cli.conftest import Cli

start = importlib.import_module("mediasift.gui.start")


@pytest.fixture(autouse=True)
def quick_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without looking for a sound device or loading Qt."""
    monkeypatch.setattr(start, "window_part", lambda: PartInfo("window", "Window", "ready", "Qt 6"))
    monkeypatch.setattr(start, "sound_part", lambda: PartInfo("sound", "Sound", "missing"))


def broken_heic(monkeypatch: pytest.MonkeyPatch) -> None:
    real = installation.library_part

    def part(name: str, *rest: object) -> PartInfo:
        if name == "heic":
            return PartInfo(name, "HEIC", "broken", detail="no DLL", advice="Install it again.")
        return real(name, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr(installation, "library_part", part)


def test_all_is_well_although_a_part_is_missing(cli_run: Cli, libdir: Path) -> None:
    document = cli_run.doc("doctor")
    assert document["ok"] is True and document["installed"] == "package"
    assert document["parts"]["sound"]["state"] == "missing"
    assert {"heic", "raw", "ffmpeg", "ffprobe", "window", "sound"} == set(document["parts"])
    assert document["library"] == {"path": str(libdir), "exists": False}
    assert not libdir.exists()


def test_a_broken_part_is_a_failure(cli_run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    broken_heic(monkeypatch)
    assert cli_run.doc("doctor", code=1)["ok"] is False
    said = cli_run.run("doctor", code=1).stdout
    assert "DOES NOT WORK" in said and "no DLL" in said and "Install it again." in said


@pytest.mark.parametrize(("ok", "code"), [(True, 0), (False, 1)])
def test_the_window_counts(
    cli_run: Cli, monkeypatch: pytest.MonkeyPatch, ok: bool, code: int
) -> None:
    looked = {
        "ok": ok,
        "failures": [] if ok else ["page 'tags' in 'ar': KeyError"],
        "pages": {"ar": ["overview"], "en": ["overview"]},
    }
    monkeypatch.setattr(start, "check_window", lambda _on_time_out: looked)
    assert cli_run.doc("doctor", "--window", code=code)["window"] == looked
    said = cli_run.run("doctor", "--window", code=code).stdout
    assert ("page 'tags' in 'ar'" in said) is not ok


def test_a_time_out_is_still_told(cli_run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    found = {"ok": False, "failures": ["page 'rules': too long"], "pages": {}}

    def hangs(on_time_out: Callable[[Mapping[str, object]], None]) -> None:
        on_time_out(found)
        raise SystemExit(1)  # the real one ends the process

    monkeypatch.setattr(start, "check_window", hangs)
    assert "too long" in cli_run.run("doctor", "--window", code=1).stdout
