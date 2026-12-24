# Settings, the library folder and disks

## The library folder

The library is the folder where MediaSift keeps its index and settings. By default:

- Windows: `%LOCALAPPDATA%\mediasift`
- Linux: `~/.local/share/mediasift`

Use another one with `--library PATH` or the variable `MEDIASIFT_HOME`. It holds:

| File | What it is |
| --- | --- |
| `library.db` | the index, your decisions and the history |
| `library.lock` | keeps two programs from writing at once |
| `config.toml` | your settings (not there until you write it) |
| `rules.json` | your changes to the rules |
| `mediasift.log` | what happened; it stays on your computer |
| `backups` | a copy of the index made before an upgrade |

Your photos are not in it. Removed files are in the quarantine folders inside your own folders.

## config.toml

Write only what you want to change. An unknown key is an error, so a typing mistake does not go
unnoticed. These are the defaults:

```
[scan]
include = []            # empty means everything
exclude = []
include_hidden = false
min_size = 0            # bytes

[jobs]
workers = 0             # a number above 0: so many files at a time
batch_size = 200
profile = "auto"        # "auto", "ssd", "hdd" or "network"

[similar]
threshold = 10          # 0 to 32, how alike pictures must be
burst_seconds = 5

[keeper]
prefer_folders = []     # see which file is suggested
avoid_folders = []

[actions]
backend = "quarantine"  # or "trash"

[tools]
ffmpeg = ""             # empty: look on PATH
ffprobe = ""
```

`include` and `exclude` are patterns on the path inside a folder, written with `/`. `*` and `?` stay
inside one name, `**` spans folders, and `[abc]` works. A pattern without `/` matches a name at any
depth, one with `/` starts at the folder, and one ending in `/` matches folders only. Excluding wins
over including.

`prefer_folders` and `avoid_folders` replace the built-in lists for every kind of group; see
[which file is suggested](rules.md).

## Hard disks, SSDs and network folders

MediaSift asks the system what each folder is stored on and reads accordingly: up to eight files at a
time from an SSD, one at a time from a hard disk (two when they are pictures, so that one is decoded
while the next is read), and four from a network folder. Several disks are read at the same time, each
at its own pace. What is found is the same in every case, only the speed differs.

`mediasift roots list` shows what was found for each folder. USB drives and virtual machines often do
not tell, and macOS is not asked yet: such a folder is an "unknown disk" and is read like an SSD. If
yours is a hard disk, or the answer is wrong, set `profile` (for all folders) or `workers` under
`[jobs]`. A `workers` above 0 wins over the profile.

Sound and video are decoded as many at a time as on an SSD, since decoding takes far longer than
reading. These numbers were chosen with a **model** of a hard disk and of a network folder (in the
model one reader hashes files about 2.5 times as fast as eight). They have not been measured on a real
hard disk or network folder yet.

## Large libraries

MediaSift is built to stay usable with 100,000 files. On one PC with an SSD, 100,000 small files were
scanned in 37 seconds and scanned again in 8. In a made-up library of that size the searches took
between 5 seconds (exact copies) and about a minute (clips), and the pages of the window opened in
about half a second. The first search also has to read and decode your files, which takes far longer
than that and depends on their size; it is done once for each file, and can be stopped and continued.

Half a million files work too, but need up to 1.7 GB of memory and more patience. Searching again
after adding files compares the whole library again. A library made by an older version is upgraded
the first time it is opened, which may take a minute.
