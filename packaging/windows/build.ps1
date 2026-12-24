<#
.SYNOPSIS
Makes the Windows installer out of a finished package. Needs Inno Setup 6.7 or newer.

.DESCRIPTION
    packaging/windows/build.ps1 -Bundle dist/MediaSift -Icons icons -Out installer

Bundle is what packaging/build.py made, Icons what packaging/icons.py made. The last line of the
output is the path of MediaSift-<version>-windows-x64-setup.exe.

The installer is not signed. With a certificate it would be, with the two programs in it and the
uninstaller, by naming the command that signs a file. Inno Setup puts the file in the place of $f:
    -SignCommand 'signtool.exe sign /fd sha256 /tr URL /td sha256 $f'
#>
param(
    [Parameter(Mandatory)][string]$Bundle,
    [Parameter(Mandatory)][string]$Icons,
    [Parameter(Mandatory)][string]$Out,
    [string]$SignCommand = ''
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

$MarkerName = 'installed-by-setup.txt'
$Root = Split-Path (Split-Path $PSScriptRoot)
$Script = Join-Path $PSScriptRoot 'mediasift.iss'

function Find-Compiler {
    $known = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue
    if ($known) { return $known.Source }
    foreach ($programs in ${env:ProgramFiles(x86)}, $env:ProgramFiles) {
        if ($programs) {
            $path = Join-Path $programs 'Inno Setup 6\ISCC.exe'
            if (Test-Path -LiteralPath $path) { return $path }
        }
    }
    throw 'Inno Setup 6 is not installed: there is no ISCC.exe'
}

function Get-SourceVersion {
    $text = Get-Content -Raw -LiteralPath (Join-Path $Root 'src/mediasift/__init__.py')
    if ($text -notmatch '__version__ = "([^"]+)"') { throw 'The source has no version' }
    return $Matches[1]
}

# 1.2.3rc1 becomes 1.2.3.0, as the package does in the properties of its programs.
function Get-VersionNumbers([string]$Version) {
    if ($Version -notmatch '^(\d+)\.(\d+)\.(\d+)') { throw "$Version is not a version like 1.2.3" }
    return "$($Matches[1]).$($Matches[2]).$($Matches[3]).0"
}

# The names in the package's folder. An update touches nothing in the chosen folder that is not
# among them, so the list is made from the package itself and cannot forget one.
function Write-Marker([string]$Folder, [string]$Path) {
    $text = Get-Content -Raw -LiteralPath $Script
    if ($text -notmatch "MarkerId = '([0-9A-F-]{36})'") { throw 'mediasift.iss has no MarkerId' }
    $lines = @(
        '# The setup program of MediaSift wrote this file. It lists what it put into this folder.'
        '# An update replaces only these. Please leave the file here.'
        $Matches[1]
        $MarkerName
    )
    $lines += Get-ChildItem -LiteralPath $Folder -Force | Sort-Object Name | ForEach-Object Name
    [IO.File]::WriteAllLines($Path, [string[]]$lines)
}

$Bundle = (Resolve-Path -LiteralPath $Bundle).ProviderPath.TrimEnd('\')
$Icons = (Resolve-Path -LiteralPath $Icons).ProviderPath.TrimEnd('\')
foreach ($needed in 'mediasift.exe', 'mediasift-window.exe', '_internal', 'licenses',
    'LICENSE.txt', 'THIRD-PARTY-NOTICES.txt') {
    if (-not (Test-Path -LiteralPath (Join-Path $Bundle $needed))) {
        throw "The package has no ${needed}: $Bundle"
    }
}
$Out = (New-Item -ItemType Directory -Force -Path $Out).FullName.TrimEnd('\')
$work = Join-Path ([IO.Path]::GetTempPath()) "mediasift-setup-$PID"
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $version = Get-SourceVersion
    $marker = Join-Path $work $MarkerName
    Write-Marker $Bundle $marker
    $options = @(
        '/Qp'
        "/O$Out"
        "/DAppVersion=$version"
        "/DAppNumbers=$(Get-VersionNumbers $version)"
        "/DBundle=$Bundle"
        "/DIcons=$Icons"
        "/DMarker=$marker"
    )
    if ($SignCommand) { $options += "/Smediasift=$SignCommand", '/DSignWith=mediasift' }
    & (Find-Compiler) @options $Script | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "The compiler failed with exit code $LASTEXITCODE" }
}
finally {
    Remove-Item -Recurse -Force -LiteralPath $work
}
$installer = Join-Path $Out "MediaSift-$version-windows-x64-setup.exe"
if (-not (Test-Path -LiteralPath $installer)) { throw "The compiler did not make $installer" }
Write-Output $installer
