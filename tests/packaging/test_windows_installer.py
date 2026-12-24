"""The Windows installer, read as text. It is compiled and tried in CI only.

What is looked at here is what must never slip in by a small change: something that reaches files
of other people, contacts the internet, or makes an update no longer find the older version.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mediasift.core.config import library_dir
from tests.packaging.support import ROOT, load_script

release_check = load_script("release_check")
WINDOWS = ROOT / "packaging" / "windows"
SCRIPT = (WINDOWS / "mediasift.iss").read_text(encoding="utf-8")
PATH_CODE = (WINDOWS / "path.iss").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github/workflows/package-windows.yml").read_text(encoding="utf-8")
APP_ID = "D68E5F93-0EE3-4C3E-A18F-96D0907B73A4"


def sections() -> dict[str, list[str]]:
    """The lines of each section without comments and lines for the preprocessor."""
    found: dict[str, list[str]] = {}
    name = ""
    for line in SCRIPT.splitlines():
        if head := re.fullmatch(r"\[(\w+)\]", line):
            name = head[1]
            assert name not in found, f"[{name}] is there twice"
            found[name] = []
        elif name and line.strip() and not line.lstrip().startswith((";", "//", "#")):
            found[name].append(line)
    return found


SECTIONS = sections()
SETUP = dict(line.split("=", 1) for line in SECTIONS["Setup"])
CODE = "\n".join(re.sub(r"//.*", "", line) for line in SECTIONS["Code"])


def routine(name: str) -> str:
    """The body of a procedure or function in the code."""
    found = re.search(rf"^(?:procedure|function) {name}\b.*?^end;", CODE, re.MULTILINE | re.DOTALL)
    assert found is not None, name
    return found[0]


def entries(section: str) -> list[dict[str, str]]:
    return [
        {key: value.strip('"') for key, value in re.findall(r'(\w+): ("[^"]*"|[^;]*)', line)}
        for line in SECTIONS[section]
    ]


def test_an_update_finds_the_older_version() -> None:
    """The identity is written in three places and may never change."""
    assert SETUP["AppId"] == "{{" + APP_ID + "}"
    assert f"MarkerId = '{APP_ID}';" in CODE
    assert APP_ID in (WINDOWS / "test_install.ps1").read_text(encoding="utf-8")


def test_the_name_is_the_one_the_release_knows() -> None:
    name = SETUP["OutputBaseFilename"].replace("{#AppVersion}", "1.2.3rc1") + ".exe"
    assert release_check.kind_of(name) == ("installer", "1.2.3rc1")


def test_no_rights_are_needed_and_all_users_can_be_chosen() -> None:
    assert SETUP["PrivilegesRequired"] == "lowest"
    assert SETUP["PrivilegesRequiredOverridesAllowed"] == "dialog"
    assert SETUP["DefaultDirName"] == r"{autopf}\MediaSift"


def test_only_a_64_bit_windows_that_qt_runs_on() -> None:
    assert SETUP["MinVersion"] == "10.0.17763"
    assert SETUP["ArchitecturesAllowed"] == "x64compatible"
    assert SETUP["ArchitecturesInstallIn64BitMode"] == "x64compatible"


def test_there_are_no_sections_that_delete_or_write_to_the_registry() -> None:
    """Files of others could be reached by a pattern in one, and no file types are taken over."""
    known = {"Setup", "Languages", "Messages", "CustomMessages", "Tasks", "Files", "Icons"}
    assert set(SECTIONS) == known | {"Run", "Code"}


def test_folders_are_only_cleared_by_their_exact_names() -> None:
    """Of all that deletes, there is DelTree on one folder with a name nobody else uses."""
    deletes = re.findall(r"\b(DelTree|DeleteFile|RemoveDir|DelayDelete\w*|Exec\w*)\((.*)", CODE)
    assert [name for name, _ in deletes] == ["DelTree", "DelTree"]
    assert deletes[0][1].startswith("Old, True, True, True)")
    assert deletes[1][1].startswith("AddBackslash(Folder) + OldParts, True, True, True)")
    assert "Old := AddBackslash(Folder) + OldParts;" in routine("MoveOldPartsAway")
    assert re.search(
        r"^  Parts = '_internal';\n  OldParts = '_internal\.mediasift-old';", CODE, re.M
    )


def test_the_old_parts_are_only_moved_when_the_marker_names_them() -> None:
    body = routine("MoveOldPartsAway")
    guard = body.index("if not IsOurs(Folder, Parts) then\n    Exit;")
    assert guard < body.index("DelTree") < body.index("RenameFile")
    assert "HasLine(Marker, MarkerId) and HasLine(Marker, Name)" in routine("IsOurs")
    uninstalling = routine("CurUninstallStepChanged")
    assert re.search(r"if IsOurs\(.*, Parts\) then\s+RemoveOldParts", uninstalling)


def test_a_folder_with_names_of_somebody_else_is_refused_before_anything_happens() -> None:
    assert "FileOrDirExists" in routine("FolderProblem")
    assert "Result := FolderProblem(ExpandConstant('{app}'));" in routine("PrepareToInstall")


def test_the_marker_is_installed_first_and_the_programs_last() -> None:
    files = entries("Files")
    assert files[0]["Source"] == "{#Marker}"
    assert files[1]["Source"] == r"{#Bundle}\_internal\*"
    assert files[-1]["Source"] == r"{#Bundle}\*.exe"
    for entry in files:
        flags = entry["Flags"].split()
        # Without it an older file with a higher version number would stay.
        assert "ignoreversion" in flags
        assert not {"external", "download", "uninsneveruninstall", "regserver"} & set(flags)


def test_the_choices_are_off_until_somebody_ticks_them() -> None:
    tasks = {entry["Name"]: entry["Flags"] for entry in entries("Tasks")}
    assert tasks == {"desktopicon": "unchecked", "path": "unchecked"}


def test_the_shortcuts_open_the_window_and_nothing_starts_by_itself() -> None:
    icons = {entry["Name"]: entry["Filename"] for entry in entries("Icons")}
    window = r"{app}\mediasift-window.exe"
    assert icons == {r"{autoprograms}\MediaSift": window, r"{autodesktop}\MediaSift": window}
    (run,) = entries("Run")
    assert run["Filename"] == window
    assert {"postinstall", "skipifsilent"} <= set(run["Flags"].split())


def test_the_internet_is_never_used() -> None:
    assert not re.search(r"Download|ShellExec|WinHttp|URLMon|external '", CODE + PATH_CODE, re.I)
    addresses = re.findall(r"https?://[^\s\"]+", SCRIPT)
    assert addresses == ["https://github.com/Ahmed41022/mediasift"]
    for key, value in SETUP.items():
        assert "{#Site}" not in value or key.endswith("URL")


def test_the_registry_is_only_written_for_the_path() -> None:
    """Whether for one user or all follows from the mode, never from a fixed root."""
    calls = re.findall(r"\bReg(?:Write|Delete|Query|Value)\w+\(([^)]*)", CODE)
    assert calls
    assert all(re.match(r"HKEY_AUTO, EnvironmentKey, 'Path'", call) for call in calls)


def test_a_path_that_cannot_be_read_is_not_written() -> None:
    assert "or not RegValueExists" in routine("ReadPath")
    for name in ("RemoveFromPath", "ChangePath"):
        body = routine(name)
        assert body.index("ReadPath(Path)") < body.index("WritePath(")


def test_setup_asks_and_never_ends_a_running_mediasift() -> None:
    assert SETUP["CloseApplications"] == "no"
    assert "AskToClose" in routine("PrepareToInstall")
    assert "AskToClose" in routine("InitializeUninstall")
    assert "taskkill" not in SCRIPT.lower()


@pytest.mark.parametrize("section", ["Messages", "CustomMessages"])
def test_every_text_is_there_in_both_languages(section: str) -> None:
    texts: dict[str, dict[str, str]] = {"en": {}, "ar": {}}
    for line in SECTIONS[section]:
        key, text = line.split("=", 1)
        language, name = key.split(".")
        texts[language][name] = text
    assert texts["en"].keys() == texts["ar"].keys()
    for name, text in texts["en"].items():
        arabic = texts["ar"][name]
        assert re.search("[\u0600-\u06ff]", arabic), name
        assert set(re.findall(r"%\d", text)) == set(re.findall(r"%\d", arabic)), name
        assert "\u2014" not in text + arabic


def test_every_text_that_is_used_exists() -> None:
    """The compiler does not look at names in the code; the setup would stop at them."""
    used = set(re.findall(r"CustomMessage\('(\w+)'\)", CODE)) | set(
        re.findall(r"\{cm:(\w+)", SCRIPT)
    )
    ours = {line.split("=")[0].split(".")[1] for line in SECTIONS["CustomMessages"]}
    of_inno_setup = {"CreateDesktopIcon", "AdditionalIcons", "LaunchProgram"}
    assert used == ours | of_inno_setup


def message(name: str) -> list[str]:
    return [line for line in SECTIONS["Messages"] if line.split("=")[0].endswith(f".{name}")]


def test_ffmpeg_is_named_and_not_brought_along() -> None:
    lines = message("FinishedLabel")
    assert len(lines) == 2
    assert all(line.endswith("winget install Gyan.FFmpeg") for line in lines)


def test_uninstalling_says_what_stays_and_where(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEDIASIFT_HOME", raising=False)
    for line in message("ConfirmUninstall") + message("UninstalledAll"):
        assert rf"%%LOCALAPPDATA%%\{library_dir().name}" in line
        assert ".mediasift-quarantine" in line


def test_an_unsigned_installer_is_the_default() -> None:
    assert "#ifdef SignWith\nSignTool={#SignWith}\n#endif" in SCRIPT
    assert '#define Signed "signonce"\n#else\n  #define Signed ""' in SCRIPT


def test_nothing_waits_for_ever_in_ci() -> None:
    """A silent setup that shows a dialog would hang until the job is stopped."""
    steps = re.split(r"\n      - ", WORKFLOW)[1:]
    for step in steps:
        assert "timeout-minutes" in step or "uses:" in step, step
    assert "workflow_call" in WORKFLOW
    assert all(re.search(r"@[0-9a-f]{40} # v", line) for line in re.findall(r"uses:.*", WORKFLOW))


def test_the_test_refuses_to_run_on_a_computer_of_somebody() -> None:
    text = (WINDOWS / "test_install.ps1").read_text(encoding="utf-8")
    guard = text.index("$env:RUNNER_ENVIRONMENT -ne 'github-hosted'")
    first_change = min(text.index(word) for word in ("New-Item", "Set-UserPath", "Install '"))
    assert text.index("throw", guard) < first_change


def test_every_file_of_the_installer_is_plain_text_with_plain_line_ends() -> None:
    for file in Path(WINDOWS).iterdir():
        assert b"\r" not in file.read_bytes(), file.name
