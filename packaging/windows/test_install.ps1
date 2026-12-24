<#
.SYNOPSIS
Installs, updates and uninstalls MediaSift on a machine that is thrown away afterwards.

.DESCRIPTION
    packaging/windows/test_install.ps1 -Installer SETUP.exe -Bundle dist/MediaSift -Work FOLDER

It writes to the registry, the PATH, the Start menu and the program folders, and uses the default
library. So it refuses to run anywhere but on a machine of GitHub. It needs administrator rights,
and the Python of the checkout for packaging/smoke.py. Everything wrong is listed at the end, and
the exit code is then 1. The logs of all setups are in FOLDER/logs.
#>
param(
    [Parameter(Mandatory)][string]$Installer,
    [Parameter(Mandatory)][string]$Bundle,
    [Parameter(Mandatory)][string]$Work
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'This test changes the computer it runs on. It runs on the machines of GitHub only.'
}

$Root = Split-Path (Split-Path $PSScriptRoot)
$Installer = (Resolve-Path -LiteralPath $Installer).ProviderPath
$Bundle = (Resolve-Path -LiteralPath $Bundle).ProviderPath.TrimEnd('\')
$Work = (New-Item -ItemType Directory -Force -Path $Work).FullName
$Logs = (New-Item -ItemType Directory -Force -Path (Join-Path $Work 'logs')).FullName
$Marker = 'installed-by-setup.txt'
$UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{D68E5F93-0EE3-4C3E-A18F-96D0907B73A4}_is1'
$MachineKey = 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
$OnePerson = Join-Path $env:LOCALAPPDATA 'Programs\MediaSift'
$Everybody = Join-Path $env:ProgramFiles 'MediaSift'
$Library = Join-Path $env:LOCALAPPDATA 'mediasift'
$Refused = 7     # exit code of a setup that stopped before it changed anything
$AnyError = -1
$script:Problems = [Collections.Generic.List[string]]::new()
$script:Runs = 0

# ---------------------------------------------------------------- saying what is wrong

function Expect($Right, [string]$Message) {
    if ($Right) { Write-Host "  ok      $Message"; return }
    Write-Host "  FAILED  $Message"
    $script:Problems.Add($Message)
}

function Expect-Same($Found, $Wanted, [string]$Message) {
    Expect ($Found -ceq $Wanted) $Message
    if ($Found -cne $Wanted) { Write-Host "          found:  $Found`n          wanted: $Wanted" }
}

# One part of the test. What goes wrong in it does not keep the next one from running.
function Test-Part([string]$Name, [scriptblock]$Steps) {
    Write-Host "::group::$Name"
    try { & $Steps }
    catch {
        Write-Host "  FAILED  $_`n$($_.ScriptStackTrace)"
        $script:Problems.Add("${Name}: $_")
    }
    finally { Write-Host '::endgroup::' }
}

# ---------------------------------------------------------------- running a setup

# Runs a program to its end and returns the exit code. One that shows a dialog would wait for
# ever: after the time limit it is ended, and the windows that are open are named.
function Invoke-Program([string]$Program, [string]$Arguments, [int]$Seconds = 300) {
    $process = [Diagnostics.Process]::Start($Program, $Arguments)
    if (-not $process.WaitForExit($Seconds * 1000)) {
        $open = Get-Process | Where-Object MainWindowTitle |
            ForEach-Object { "$($_.ProcessName): $($_.MainWindowTitle)" }
        taskkill /F /T /PID $process.Id | Out-Null
        throw "Not over after $Seconds seconds: $Program $Arguments. Windows: $($open -join '; ')"
    }
    return $process.ExitCode
}

function Install([string]$Arguments = '', [int]$ExitCode = 0) {
    $script:Runs++
    $log = Join-Path $Logs "$($script:Runs)-install.txt"
    $began = Get-Date
    $silent = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$log`""
    $found = Invoke-Program $Installer "$silent $Arguments"
    $took = [int]((Get-Date) - $began).TotalSeconds
    $right = if ($ExitCode -eq $AnyError) { $found -ne 0 } else { $found -eq $ExitCode }
    Expect $right "exit code $found of: install $Arguments ($took s, log $($script:Runs))"
    if (-not $right -and (Test-Path $log)) { Get-Content $log -Tail 25 | Out-Host }
}

# The uninstaller runs from a copy of itself and may come back before that one is done.
function Uninstall([string]$Folder) {
    $script:Runs++
    $log = Join-Path $Logs "$($script:Runs)-uninstall.txt"
    $program = Join-Path $Folder 'unins000.exe'
    $code = Invoke-Program $program "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$log`""
    if ($code -eq 0) {
        for ($i = 0; $i -lt 60 -and (Test-Path -LiteralPath $program); $i++) { Start-Sleep 1 }
        Start-Sleep 2
    }
    return $code
}

# ---------------------------------------------------------------- looking at the machine

# Every file below a folder with its content, one line each, to compare as a whole.
function Get-Content-Of([string]$Folder) {
    $lines = Get-ChildItem -LiteralPath $Folder -Recurse -Force -File | ForEach-Object {
        $name = $_.FullName.Substring($Folder.Length)
        "$name $($_.LastWriteTimeUtc.Ticks) $((Get-FileHash -LiteralPath $_.FullName).Hash)"
    }
    return ($lines | Sort-Object) -join "`n"
}

function Get-Names([string]$Folder) {
    return @(Get-ChildItem -LiteralPath $Folder -Recurse -Force -File |
            ForEach-Object { $_.FullName.Substring($Folder.Length + 1) } | Sort-Object)
}

function Open-Environment([bool]$Machine, [bool]$Writable = $false) {
    if ($Machine) { return [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($MachineKey, $Writable) }
    return [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $Writable)
}

# The PATH as it is written, with its kind in front.
function Get-RawPath([bool]$Machine) {
    $key = Open-Environment $Machine
    try {
        $text = $key.GetValue('Path', $null, 'DoNotExpandEnvironmentNames')
        if ($null -eq $text) { return 'none' }
        return "$($key.GetValueKind('Path')) $text"
    }
    finally { $key.Close() }
}

function Set-UserPath([string]$Raw) {
    $key = Open-Environment $false $true
    try {
        if ($Raw -eq 'none') { $key.DeleteValue('Path', $false); return }
        $kind, $text = $Raw -split ' ', 2
        $key.SetValue('Path', $text, $kind)
    }
    finally { $key.Close() }
}

# What a new terminal says: it gets its PATH from the registry, not from this process.
function Invoke-NewTerminal([string]$Command) {
    $before = $env:PATH
    try {
        $parts = foreach ($for in 'Machine', 'User') { [Environment]::GetEnvironmentVariable('Path', $for) }
        $env:PATH = $parts -join ';'
        return (& "$env:SystemRoot\System32\cmd.exe" /d /c $Command 2>&1 | Out-String).Trim()
    }
    finally { $env:PATH = $before }
}

function Test-Smoke([string]$Folder, [string]$Parts) {
    python (Join-Path $Root 'packaging\smoke.py') --cli "$Folder\mediasift.exe" `
        --window "$Folder\mediasift-window.exe" --expect $Parts --work "$Work\smoke" | Out-Host
    Expect ($LASTEXITCODE -eq 0) "the installed programs pass the smoke test: $Folder"
}

# Everything of the package is there as it was built.
function Test-Files([string]$Folder) {
    $wrong = foreach ($name in Get-Names $Bundle) {
        $there = Join-Path $Folder $name
        if (-not (Test-Path -LiteralPath $there)) { "$name is missing"; continue }
        $hashes = foreach ($file in $there, (Join-Path $Bundle $name)) { (Get-FileHash -LiteralPath $file).Hash }
        if ($hashes[0] -ne $hashes[1]) { "$name is another file" }
    }
    Expect (-not $wrong) "every file of the package is installed $(($wrong | Select-Object -First 5) -join ', ')"
    Expect (Test-Path -LiteralPath (Join-Path $Folder $Marker)) 'the marker is there'
    Expect (-not (Test-Path -LiteralPath (Join-Path $Folder '_internal.mediasift-old'))) 'nothing is left of an older version'
}

function Test-Shortcut([string]$Folder, [string]$Target, [bool]$There) {
    $file = Join-Path $Folder 'MediaSift.lnk'
    Expect ((Test-Path -LiteralPath $file) -eq $There) "shortcut in ${Folder}: $There"
    if ($There -and (Test-Path -LiteralPath $file)) {
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut($file)
        Expect-Same $link.TargetPath $Target 'the shortcut opens the window'
    }
}

function Test-Registry([string]$Hive, [string]$Folder) {
    $entry = Get-ItemProperty -LiteralPath "${Hive}:\$UninstallKey"
    $version = (Get-Item $Installer).Name -replace '^MediaSift-(.+)-windows-x64-setup\.exe$', '$1'
    Expect-Same $entry.DisplayName 'MediaSift' 'name in the list of programs'
    Expect-Same $entry.DisplayVersion $version 'version in the list of programs'
    Expect-Same $entry.Publisher 'Ahmed Ragab' 'publisher in the list of programs'
    Expect-Same $entry.InstallLocation "$Folder\" 'folder in the list of programs'
}

function Test-NothingLeft([string]$Hive, [string]$Folder) {
    Expect (-not (Test-Path -LiteralPath $Folder)) "the folder is gone: $Folder"
    Expect (-not (Test-Path -LiteralPath "${Hive}:\$UninstallKey")) 'the entry in the list of programs is gone'
}

# ---------------------------------------------------------------- the test

$BeforeAll = Get-RawPath $false
$UserStart = [Environment]::GetFolderPath('Programs')
$UserDesktop = [Environment]::GetFolderPath('DesktopDirectory')
$MachineStart = [Environment]::GetFolderPath('CommonPrograms')
$MachineDesktop = [Environment]::GetFolderPath('CommonDesktopDirectory')

Test-Part 'The installer itself' {
    $info = (Get-Item $Installer).VersionInfo
    Expect-Same "$($info.CompanyName)".Trim() 'Ahmed Ragab' 'publisher in its properties'
    Expect-Same "$($info.ProductName)".Trim() 'MediaSift' 'product in its properties'
    Expect ((Get-Item $Installer).Name -like "*-$("$($info.ProductVersion)".Trim())-*") 'version in its properties'
}

Test-Part 'The PATH as text' {
    $compiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue | ForEach-Object Source
    if (-not $compiler) { $compiler = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
    & $compiler /Qp "/O$Work" (Join-Path $PSScriptRoot 'test_path.iss') | Out-Host
    Expect ($LASTEXITCODE -eq 0) 'test_path.iss is compiled'
    $results = Join-Path $Work 'path.txt'
    Invoke-Program "$Work\test-path.exe" "/VERYSILENT /SUPPRESSMSGBOXES /RESULTS=`"$results`"" 60 | Out-Null
    Expect-Same (Get-Content -Raw $results).Trim() 'ok' 'an entry is added and taken out again without a trace'
}

# A long PATH of the kind Windows makes, with variables and a ";" at the end.
$LongPath = 'ExpandString C:\first;%USERPROFILE%\second;' + (((1..80) | ForEach-Object { "C:\folder $_\with a long name\bin" }) -join ';') + ';'

Test-Part '1. Install for one user' {
    Set-UserPath $LongPath
    Install '/MERGETASKS=path'
    Test-Files $OnePerson
    Test-Registry 'HKCU' $OnePerson
    Test-Shortcut $UserStart "$OnePerson\mediasift-window.exe" $true
    Test-Shortcut $UserDesktop '' $false
    Expect (-not (Test-Path -LiteralPath "HKLM:\$UninstallKey")) 'nothing is installed for all users'
    Expect-Same (Get-RawPath $false) "$LongPath$OnePerson;" 'the PATH has one entry more'
    Expect-Same (Invoke-NewTerminal 'where mediasift') "$OnePerson\mediasift.exe" 'a new terminal finds mediasift'
    Expect ((Invoke-NewTerminal 'mediasift --version') -match 'mediasift') 'and runs it'
    Test-Smoke $OnePerson 'heic,raw,window,ffmpeg'
}

Test-Part '2. Install again over it' {
    Set-Content -LiteralPath "$OnePerson\_internal\old-part.dll" 'of an older version'
    Set-Content -LiteralPath "$OnePerson\my notes.txt" 'not of MediaSift'
    Install
    Expect (-not (Test-Path -LiteralPath "$OnePerson\_internal\old-part.dll")) 'an old part is gone'
    Expect (Test-Path -LiteralPath "$OnePerson\my notes.txt") 'a file beside the programs stays'
    Test-Files $OnePerson
    Expect-Same (Get-RawPath $false) "$LongPath$OnePerson;" 'the PATH still has one entry'
    Install "/DIR=`"$Work\elsewhere`"" $Refused
    Expect (-not (Test-Path -LiteralPath "$Work\elsewhere")) 'no second copy in another folder'
}

Test-Part '3. While MediaSift runs' {
    $env:MEDIASIFT_HOME = Join-Path $Work 'running'
    $window = Start-Process "$OnePerson\mediasift-window.exe" -PassThru
    Remove-Item Env:MEDIASIFT_HOME
    try {
        Start-Sleep 10
        Expect (-not $window.HasExited) 'the window is open'
        $before = Get-Content-Of $OnePerson
        Install '' $Refused
        Expect ((Uninstall $OnePerson) -ne 0) 'uninstalling is refused'
        Expect (-not $window.HasExited) 'the window is still open'
        Expect ((Get-Content-Of $OnePerson) -ceq $before) 'not a file was changed'
        Expect (Test-Path -LiteralPath "HKCU:\$UninstallKey") 'it is still in the list of programs'
    }
    finally { taskkill /F /T /PID $window.Id | Out-Null; Start-Sleep 2 }
}

Test-Part '4. An update that fails halfway' {
    $before = Get-Content-Of $OnePerson
    # This file comes after _internal and cannot be replaced while it is open.
    $open = [IO.File]::Open("$OnePerson\THIRD-PARTY-NOTICES.txt", 'Open', 'Read', 'None')
    try { Install '' $AnyError } finally { $open.Close() }
    Expect ((Get-Content-Of $OnePerson) -ceq $before) 'the older version is there again, file for file'
    Expect-Same (Get-RawPath $false) "$LongPath$OnePerson;" 'the PATH was not touched'
    Expect ((Invoke-NewTerminal 'mediasift --version') -match 'mediasift') 'and it still works'
}

Test-Part '5. Uninstall, and what stays' {
    $photos = (New-Item -ItemType Directory -Path (Join-Path $Work 'photos صور')).FullName
    $bytes = [byte[]]::new(5000)
    [Random]::new(7).NextBytes($bytes)
    foreach ($name in 'one.jpg', 'two.jpg') { [IO.File]::WriteAllBytes("$photos\$name", $bytes) }
    foreach ($command in @('scan', $photos), @('dupes'), @('review', '--auto'), @('apply', '--yes')) {
        & "$OnePerson\mediasift.exe" @command | Out-Host
        Expect ($LASTEXITCODE -eq 0) "mediasift $($command[0]) with the default library"
    }
    Set-Content -LiteralPath "$Library\config.toml" "[actions]`nbackend = `"quarantine`""
    Expect (Test-Path -LiteralPath "$Library\library.db") "the library is in $Library"
    Expect (Test-Path -LiteralPath "$photos\.mediasift-quarantine") 'there is a quarantine folder'
    $libraryBefore = Get-Content-Of $Library
    $photosBefore = Get-Content-Of $photos
    Set-Content -LiteralPath "$OnePerson\_internal\mine.txt" 'not of MediaSift'
    Expect-Same (Uninstall $OnePerson) 0 'exit code of uninstalling'
    Expect ((Get-Content-Of $Library) -ceq $libraryBefore) 'the library is the same, byte for byte'
    Expect ((Get-Content-Of $photos) -ceq $photosBefore) 'photos and quarantine are the same, byte for byte'
    Expect-Same ((Get-Names $OnePerson) -join ', ') '_internal\mine.txt, my notes.txt' 'only the files of somebody else stay'
    Expect (-not (Test-Path -LiteralPath "HKCU:\$UninstallKey")) 'the entry in the list of programs is gone'
    Test-Shortcut $UserStart '' $false
    Expect-Same (Get-RawPath $false) $LongPath 'the PATH is as before, to the last character'
}

Test-Part '6. For all users' {
    Set-UserPath 'none'
    $before = Get-RawPath $true
    Install '/ALLUSERS /MERGETASKS=path,desktopicon'
    Test-Files $Everybody
    Test-Registry 'HKLM' $Everybody
    Test-Shortcut $MachineStart "$Everybody\mediasift-window.exe" $true
    Test-Shortcut $MachineDesktop "$Everybody\mediasift-window.exe" $true
    $end = if ($before.EndsWith(';')) { "$Everybody;" } else { ";$Everybody" }
    Expect-Same (Get-RawPath $true) "$before$end" 'the PATH of all users has one entry more'
    Expect-Same (Get-RawPath $false) 'none' 'the PATH of this user has none'
    Expect-Same (Invoke-NewTerminal 'where mediasift') "$Everybody\mediasift.exe" 'a new terminal finds mediasift'
    Test-Smoke $Everybody 'heic,raw,window'
    Expect-Same (Uninstall $Everybody) 0 'exit code of uninstalling'
    Test-NothingLeft 'HKLM' $Everybody
    Test-Shortcut $MachineStart '' $false
    Test-Shortcut $MachineDesktop '' $false
    Expect-Same (Get-RawPath $true) $before 'the PATH of all users is as before, to the last character'
}

Test-Part '7. Into a folder that holds other things' {
    $folder = Join-Path $Work 'صور العائلة and more'
    New-Item -ItemType Directory -Path "$folder\.mediasift-quarantine\1", "$folder\_internal" | Out-Null
    Set-Content -LiteralPath "$folder\beach.jpg" 'a photo'
    Set-Content -LiteralPath "$folder\.mediasift-quarantine\1\old.jpg" 'removed'
    Set-Content -LiteralPath "$folder\_internal\python3.dll" 'of another program'
    $target = "/CURRENTUSER /LANG=ar /MERGETASKS=path /DIR=`"$folder`""
    $before = Get-Content-Of $folder
    Install $target $Refused
    Expect ((Get-Content-Of $folder) -ceq $before) 'a folder with an _internal of somebody else is left alone'
    Remove-Item -Recurse -LiteralPath "$folder\_internal"
    Set-Content -LiteralPath "$folder\LICENSE.txt" 'of another program'
    $before = Get-Content-Of $folder
    Install $target $Refused
    Expect ((Get-Content-Of $folder) -ceq $before) 'and so is one with a LICENSE.txt of somebody else'
    Remove-Item -LiteralPath "$folder\LICENSE.txt"
    $before = Get-Content-Of $folder
    Install $target
    Test-Files $folder
    Expect-Same (Get-RawPath $false) "ExpandString $folder" 'a PATH that was not there has one entry'
    Test-Smoke $folder 'heic,raw,window'
    Install
    Test-Files $folder
    Expect-Same (Get-RawPath $false) "ExpandString $folder" 'and still has one after an update'
    Expect-Same (Uninstall $folder) 0 'exit code of uninstalling'
    Expect ((Get-Content-Of $folder) -ceq $before) 'the photos there are the same, and nothing else is left'
    foreach ($name in '_internal', 'licenses') {
        Expect (-not (Test-Path -LiteralPath "$folder\$name")) "no empty folder $name is left"
    }
    Expect-Same (Get-RawPath $false) 'none' 'the PATH is gone again'
}

Test-Part '8. An entry in the PATH that somebody else made' {
    # A plain text value, and the same folder written in another way.
    $before = "String C:\first;`"$($OnePerson.ToUpper())\`";C:\last"
    Set-UserPath $before
    Remove-Item -Recurse -Force -LiteralPath $OnePerson
    Install '/MERGETASKS=path'
    Expect-Same (Get-RawPath $false) $before 'no second entry is added'
    Install '/MERGETASKS=!path'
    Expect-Same (Get-RawPath $false) $before 'nor is that one removed when the choice is taken back'
    Expect-Same (Uninstall $OnePerson) 0 'exit code of uninstalling'
    Test-NothingLeft 'HKCU' $OnePerson
    Expect-Same (Get-RawPath $false) $before 'nor by uninstalling'
    Set-UserPath 'String C:\first'
    Install '/MERGETASKS=path'
    Expect-Same (Get-RawPath $false) "String C:\first;$OnePerson" 'one is added to a plain text value'
    Install '/MERGETASKS=!path'
    Expect-Same (Get-RawPath $false) 'String C:\first' 'and removed when the choice is taken back'
    Expect-Same (Uninstall $OnePerson) 0 'exit code of uninstalling again'
}

Set-UserPath $BeforeAll
if ($script:Problems.Count) {
    Write-Host "`n$($script:Problems.Count) things are wrong:"
    $script:Problems | ForEach-Object { Write-Host "::error::$_" }
    exit 1
}
Write-Host "`nEverything works."
exit 0
