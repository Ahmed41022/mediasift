# MediaSift

MediaSift finds duplicate and near-duplicate photos, videos and music on Windows and Linux, suggests
which copy to keep and why, and cleans up **without ever losing a file by accident**. It has a window
(English and Arabic) and a command line. [بالعربية](docs/ar.md)

![The window showing similar pictures: a beach photo beside an edited and a copied version, each marked keep or remove with the reason](docs/images/similar-pictures.png)

## Promises

- **Nothing is deleted directly.** Files move to a quarantine folder, or to the Recycle Bin / Trash.
- **Everything can be undone,** a whole session at a time. Every move is logged before it happens.
- **You see it first.** Nothing is removed until you confirm a list of what would move.
- **Local only.** No account, no cloud, no online lookups. MediaSift never contacts the internet.

## What it does

- Finds identical files; pictures that were resized, recompressed, edited or sent through a
  messenger; bursts; videos in another size or format; clips cut out of longer videos; songs and
  voice notes by their sound.
- Puts photos and videos in order by date, music by its tags, and imports only what is new from a
  memory card.
- Lets you decide from your phone, in your own network.

![The window in dark colours showing three copies of one song with their waveforms: a FLAC, an MP3 and an Opus file](docs/images/similar-sounds-dark.png)

## Install

Releases are on the [Releases page](https://github.com/Ahmed41022/mediasift/releases). Until there
is one there, install [from source](#from-source).

### Windows

For 64-bit Windows 10 (version 1809 or newer) and Windows 11. Download
`MediaSift-<version>-windows-x64-setup.exe` and run it. It installs for you alone and needs no
administrator rights. You can choose to install for all users, and to add the `mediasift` command
to your PATH.

**The installer is not signed, so Windows will warn you** ("Windows protected your PC"). First check
that the file is the one that was published. In PowerShell:

```
Get-FileHash .\MediaSift-<version>-windows-x64-setup.exe
```

The result must be the same as the line for this file in `SHA256SUMS` on the Releases page (capital
and small letters do not matter). If it is, choose "More info", then "Run anyway". If it is not,
delete the file.

### Linux

Download `MediaSift-<version>-x86_64.AppImage` and `SHA256SUMS`, then:

```
sha256sum --check --ignore-missing SHA256SUMS
chmod +x MediaSift-<version>-x86_64.AppImage
./MediaSift-<version>-x86_64.AppImage                   # the window
./MediaSift-<version>-x86_64.AppImage scan ~/Pictures   # the command line
```

A link to it with the name `mediasift` is always the command line. It is built on Ubuntu 22.04 and is
not meant for older systems. If it says that FUSE is missing, put
`--appimage-extract-and-run` right after the file name.

### From source

Python 3.11 or newer. In a copy of this repository:

```
python -m venv .venv
.venv\Scripts\activate              # Linux: source .venv/bin/activate
pip install ".[gui,heic,raw]"
mediasift --help
```

`gui` is the window, `heic` and `raw` read those pictures. Leave out what you do not need.

### ffmpeg, for videos and music

Videos and sound need **ffmpeg** (ffmpeg and ffprobe), a separate free program that MediaSift does
not include: `winget install Gyan.FFmpeg` on Windows, `sudo apt install ffmpeg` on Debian or Ubuntu,
or [ffmpeg.org](https://ffmpeg.org/download.html). Without it everything else works.

## First steps in the window

Start MediaSift from the Start menu or the AppImage (from source: `mediasift gui`).

1. **Add a folder** on the Overview page, then **Scan**.
2. Find duplicates, similar pictures, videos or sounds, then **Suggest what to keep**.
3. Look through a page of groups. **K** keeps one file and marks the others, **W** says why.
4. **Apply decisions…** shows what would move. Confirm, or go back.
5. **History** undoes it.

## First steps on the command line

```
mediasift scan D:\Photos    # adds the folder, then scans it
mediasift dupes             # identical files, biggest savings first
mediasift review --auto     # suggest what to keep in each group
mediasift apply             # dry run: what would move
mediasift apply --yes       # move it to the quarantine folder
mediasift undo              # and bring it back
```

## On your phone

Open the page **Phone** in the window and turn it on. Scan the QR code with your phone, and mark
files to keep or remove. The phone only decides: files move on the PC. The connection is not
encrypted, so use your home network. [More](docs/guide/phone.md)

## Limits, and what was not tested

- This is an early version. It has been tested with generated files. It has not been tried on real
  people's libraries, on a real phone, or by ear; see [the manual tests](docs/manual-tests.md).
- How it reads hard disks and network folders was chosen with a model, not measured on real ones.
- It is made to stay usable with 100,000 files. Half a million work, but need up to 1.7 GB of memory.
- A voice you can hardly hear can still pass for a copy. Read the plan before you apply it.
- The window plays videos without sound, a few pictures a second.
- macOS has not been tried.

## Guide

- [The window](docs/guide/window.md) and [the command line](docs/guide/command-line.md)
- [Videos](docs/guide/videos.md) and [music and voice notes](docs/guide/music.md)
- [Organizing and importing](docs/guide/organize-import.md)
- [Which file is suggested](docs/guide/rules.md)
- [Your phone](docs/guide/phone.md), [settings](docs/guide/settings.md) and
  [troubleshooting](docs/guide/troubleshooting.md)
- To work on MediaSift: [CONTRIBUTING.md](CONTRIBUTING.md)

## Licence

[MIT](LICENSE)
