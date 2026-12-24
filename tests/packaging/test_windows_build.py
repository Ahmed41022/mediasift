"""``packaging/windows/build.ps1`` with a program in the place of the compiler."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mediasift import __version__
from tests.packaging.support import ROOT

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="it makes the Windows installer")

NAMES = ["LICENSE.txt", "THIRD-PARTY-NOTICES.txt", "_internal", "licenses"]
PROGRAMS = ["mediasift-window.exe", "mediasift.exe"]

# Writes down what it was given, and makes the file the compiler would make.
COMPILER = """\
import json, os, sys
from pathlib import Path
options = {o[1]: o[2:] for o in sys.argv[1:-1] if not o.startswith("/D")}
defines = dict(o[2:].split("=", 1) for o in sys.argv[1:-1] if o.startswith("/D"))
marker = Path(defines["Marker"])
told = {"options": options, "defines": defines, "script": sys.argv[-1],
        "marker_name": marker.name, "marker": marker.read_text("utf-8").splitlines()}
Path(os.environ["TOLD"]).write_text(json.dumps(told), "utf-8")
name = f"MediaSift-{defines['AppVersion']}-windows-x64-setup.exe"
(Path(options["O"]) / name).write_bytes(b"MZ")
"""


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    folder = tmp_path / "صور a b" / "MediaSift"
    for name in ("_internal", "licenses"):
        (folder / name).mkdir(parents=True)
    for name in (*NAMES[:2], *PROGRAMS):
        (folder / name).write_bytes(b"")
    return folder


def build(
    tmp_path: Path, bundle: Path, *more: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the script. Returns how it ended, and the file with what the compiler was told."""
    from pip._vendor.distlib.scripts import ScriptMaker  # the only maker of small programs here

    tools, told = tmp_path / "tools", tmp_path / "told.json"
    tools.mkdir()
    (tools / "compiler.py").write_text(COMPILER, encoding="utf-8")
    maker = ScriptMaker(None, str(tools))
    maker.variants = {""}
    maker.executable = sys.executable
    maker.script_template = f"exec(open({str(tools / 'compiler.py')!r}, encoding='utf-8').read())"
    maker.make("ISCC = compiler:main")
    icons = tmp_path / "icons"
    icons.mkdir()
    environment = {**os.environ, "TOLD": str(told)}
    environment["PATH"] = f"{tools}{os.pathsep}{environment['PATH']}"
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    command += [str(ROOT / "packaging/windows/build.ps1"), "-Bundle", str(bundle)]
    command += ["-Icons", str(icons), "-Out", str(tmp_path / "out"), *more]
    done = subprocess.run(
        command, env=environment, capture_output=True, text=True, errors="replace", timeout=120
    )
    return done, told


def test_the_compiler_gets_everything_and_the_marker_names_the_package(
    tmp_path: Path, bundle: Path
) -> None:
    done, told = build(tmp_path, bundle)
    assert done.returncode == 0, done.stderr + done.stdout
    installer = tmp_path / "out" / f"MediaSift-{__version__}-windows-x64-setup.exe"
    assert installer.is_file()
    assert done.stdout.strip().endswith(installer.name)
    found = json.loads(told.read_text("utf-8"))
    defines = found["defines"]
    assert defines["AppVersion"] == __version__
    assert defines["AppNumbers"].count(".") == 3
    assert Path(defines["Bundle"]) == bundle
    assert Path(found["script"]).name == "mediasift.iss"
    assert "SignWith" not in defines and "S" not in found["options"]
    assert found["marker_name"] == "installed-by-setup.txt"
    comments = [line for line in found["marker"] if line.startswith("#")]
    script = (ROOT / "packaging/windows/mediasift.iss").read_text("utf-8")
    identity, *names = found["marker"][len(comments) :]
    assert f"MarkerId = '{identity}';" in script
    assert sorted(names) == sorted([*NAMES, *PROGRAMS, "installed-by-setup.txt"])
    assert not Path(defines["Marker"]).exists(), "it leaves its temporary folder behind"


def test_a_sign_tool_is_passed_on_when_one_is_given(tmp_path: Path, bundle: Path) -> None:
    done, told = build(tmp_path, bundle, "-SignCommand", "signtool.exe sign /a $f")
    assert done.returncode == 0, done.stderr + done.stdout
    found = json.loads(told.read_text("utf-8"))
    assert found["options"]["S"] == "mediasift=signtool.exe sign /a $f"
    assert found["defines"]["SignWith"] == "mediasift"


def test_a_package_without_its_licences_is_refused(tmp_path: Path, bundle: Path) -> None:
    (bundle / "THIRD-PARTY-NOTICES.txt").unlink()
    done, told = build(tmp_path, bundle)
    assert done.returncode != 0
    assert "THIRD-PARTY-NOTICES.txt" in done.stderr
    assert not told.exists()
