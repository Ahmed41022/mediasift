"""``mediasift gui`` loads the window by name and passes the library folder and language."""

from __future__ import annotations

import importlib
import importlib.util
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


def failing(monkeypatch: pytest.MonkeyPatch, problem: Exception, *, pyside: bool) -> None:
    real, real_spec = importlib.import_module, importlib.util.find_spec

    def load(name: str) -> object:
        if name == "mediasift.gui.app":
            raise problem
        return real(name)

    def spec(name: str, *rest: object) -> object:
        if name == "PySide6":
            return object() if pyside else None
        return real_spec(name, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr(importlib, "import_module", load)
    monkeypatch.setattr(importlib.util, "find_spec", spec)


def test_gui_without_pyside_says_how_to_install(
    cli_run: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing(monkeypatch, ModuleNotFoundError("No module named 'PySide6'"), pyside=False)
    assert "PySide6-Essentials" in cli_run.run("gui", code=1).stderr


@pytest.mark.parametrize(
    "problem",
    [
        ImportError("cannot import name 'QtNetwork' from 'PySide6'"),
        ImportError("libEGL.so.1: cannot open shared object file: No such file or directory"),
        RuntimeError("something else"),
    ],
)
def test_any_other_error_is_not_blamed_on_pyside(
    cli_run: Cli, monkeypatch: pytest.MonkeyPatch, problem: Exception
) -> None:
    failing(monkeypatch, problem, pyside=True)
    said = cli_run.run("gui", code=1).stderr
    assert "PySide6-Essentials" not in said and str(problem) in said
