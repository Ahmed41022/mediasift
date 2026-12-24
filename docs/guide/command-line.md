# The command line

`mediasift <command> --help` lists every option of a command.

## Global options

They go before the command, for example `mediasift --json dupes`.

| Option | What it does |
| --- | --- |
| `--library PATH` | the folder of the library (default: your data folder, or `MEDIASIFT_HOME`) |
| `--json` | one JSON document on stdout, `"schema": "mediasift/1"`; messages and progress go to stderr |
| `--debug` | show tracebacks and debug messages |
| `-v` | log what happens to stderr (twice: in detail) |
| `--version` | the version |

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | done |
| 1 | failure |
| 2 | wrong usage, or a damaged setting |
| 3 | done, but some files had problems |
| 4 | refused for safety |
| 5 | the library is in use by another MediaSift, or was made by a newer one |
| 130 | cancelled with Ctrl+C (what was indexed so far is kept) |

## Folders and looking

```
mediasift scan D:\Photos          # adds the folder the first time, then scans it
mediasift scan                    # scans all folders again
mediasift dupes                   # identical files, biggest savings first
mediasift dupes --all --min-size 1MB
mediasift stats                   # what the library holds
mediasift report --html dupes.html --csv dupes.csv
```

`scan` takes folder numbers (from `roots list`) or paths. These commands change nothing in your
folders. `report` never overwrites a file, and the HTML page is one file that loads nothing from the
web.

```
mediasift roots add D:\Photos
mediasift roots add D:\Archive --read-only    # match files here, but never act on them
mediasift roots add D:\Best --rank 1          # a higher rank keeps this folder's files
mediasift roots list
mediasift roots disable 2                     # leave a folder out; enable brings it back
mediasift roots enable 2
mediasift roots accept-volume 2               # the drive there was replaced on purpose
```

A folder that contains or lies in another one is refused.

## Cleaning up, safely

```
mediasift review --auto              # suggest a file to keep in every group, with the reason
mediasift review --set 12 345 keep   # your own decision (group #12, file [345]) always wins
mediasift review --forget 12         # forget your decisions in a group
mediasift apply                      # dry run: what would move where, and the space freed
mediasift apply --yes                # move the files marked "remove" to the quarantine folder
mediasift apply --yes --to trash     # or to the Recycle Bin / Trash instead
mediasift history                    # what was done, session by session
mediasift undo                       # bring the latest session's files back
mediasift undo 3                     # or an older session
```

Nothing is ever deleted. Each file is checked again right before it moves (still there, unchanged
since the scan, not read-only, and a kept copy still exists); every move is logged first and can be
undone. The quarantine folder is `.mediasift-quarantine` inside each folder.

A group whose files were moved away is not listed any more, and `undo` brings it back with your
decisions. Files that a scan does not find, that changed since the search, or that are in a disabled
folder are left out of the groups in the same way. Search again to look at new and changed files.

`--kind` chooses the kind of group for `review`, `apply` and `report`: `exact` (the default),
`similar`, `bursts`, `similar_video`, `video_clip`, `audio`, `voice` or `tags`.

## Similar pictures and bursts

```
mediasift similar                   # resized, recompressed, WhatsApp, edited, screenshot copies
mediasift similar --threshold strict
mediasift review --kind similar --auto
mediasift apply --kind similar
mediasift bursts                    # shots seconds apart; nothing in them is removed by itself
mediasift report --kind similar --html similar.html
```

`--threshold` is `strict`, `normal`, `loose`, or a number from 0 to 32.

## Videos, music, organizing, importing, rules

See [videos](videos.md), [music and voice notes](music.md),
[organizing and importing](organize-import.md) and [which file is suggested](rules.md).

## Is everything there?

```
mediasift doctor            # version, HEIC and RAW, ffmpeg, sound and the window
mediasift doctor --window   # also opens every page of the window, unseen
```
