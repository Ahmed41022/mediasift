"""``mediasift gui`` loads the window by name and passes the library folder and language."""

from __future__ import annotations

import importlib
import types
from pathlib import Path

import pytest

from tests.cli.conftest import Cli


def test_gui_runs_the_window_on_the_library(
    cli_run: Cli, libdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[object] = []
    fake = types.SimpleNamespace(run=lambda library, language: called.append(library) or 0)
    real = importlib.import_module

    def load(name: str) -> object:
        return fake if name == "mediasift.gui.app" else real(name)

    monkeypatch.setattr(importlib, "import_module", load)
    cli_run.run("gui")
    assert called == [str(libdir)]


def test_gui_passes_the_window_exit_code(cli_run: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = types.SimpleNamespace(run=lambda library, language: 5)
    real = importlib.import_module
    monkeypatch.setattr(
        importlib, "import_module", lambda name: fake if name == "mediasift.gui.app" else real(name)
    )
    cli_run.run("gui", code=5)


@pytest.mark.parametrize(("given", "passed"), [((), None), (("--language", "ar"), "ar")])
def test_gui_passes_the_language(
    cli_run: Cli, monkeypatch: pytest.MonkeyPatch, given: tuple[str, ...], passed: str | None
) -> None:
    languages: list[object] = []
    fake = types.SimpleNamespace(run=lambda _library, language: languages.append(language) or 0)
    real = importlib.import_module
    monkeypatch.setattr(
        importlib, "import_module", lambda name: fake if name == "mediasift.gui.app" else real(name)
    )
    cli_run.run("gui", *given)
    assert languages == [passed]


def test_gui_refuses_an_unknown_language(cli_run: Cli) -> None:
    result = cli_run.run("gui", "--language", "xx", code=2)
    assert "--language" in result.stderr


def test_gui_without_pyside_says_how_to_install(
    cli_run: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = importlib.import_module

    def load(name: str) -> object:
        if name == "mediasift.gui.app":
            raise ImportError("No module named 'PySide6'")
        return real(name)

    monkeypatch.setattr(importlib, "import_module", load)
    result = cli_run.run("gui", code=1)
    assert "mediasift[gui]" in result.stderr
