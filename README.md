# MediaSift

Find duplicate photos, videos and audio on Windows and Linux, pick the best version, and clean up **without ever losing a file by accident**.

> Early development: see [docs/PLAN.md](docs/PLAN.md) for the roadmap.

## Promises

- **Nothing is deleted directly.** Files move to a quarantine folder, or to the Recycle Bin / Trash.
- **Everything can be undone,** a whole session at a time.
- **Local only.** No cloud, no online lookups.

## Install (from source)

```
pip install -e .
mediasift --help
```

Python 3.11 or newer. Optional: `pip install -e ".[heic,raw]"` for HEIC and RAW photos, and
`pip install -e ".[gui]"` for the window.

## Usage

```
mediasift scan D:\Photos        # adds the folder the first time, then scans it
mediasift dupes                  # finds identical files, biggest savings first
mediasift dupes --all --min-size 1MB
mediasift stats                  # what the library holds
mediasift report --html dupes.html --csv dupes.csv
```

Folders: `mediasift roots add|list|disable|enable|accept-volume`. `scan` takes folder numbers
(from `roots list`) or paths. Nothing is changed on disk by these commands.

### Cleaning up, safely

```
mediasift review --auto          # suggest a file to keep in every group, with the reason
mediasift review --set 12 345 keep   # your own decision (group #12, file [345]) always wins
mediasift apply                  # dry run: what would move where, and the space freed
mediasift apply --yes            # move the files marked "remove" to the quarantine folder
mediasift apply --yes --to trash # ...or to the Recycle Bin / Trash instead
mediasift history                # what was done, session by session
mediasift undo                   # bring the latest session's files back
```

Nothing is ever deleted. Each file is checked again right before it moves (still there,
unchanged since the scan, not read-only, and a kept copy still exists); every move is logged
first and can be undone. The quarantine folder is `.mediasift-quarantine` inside each folder.

### Similar pictures and bursts

```
mediasift similar                # resized, recompressed, WhatsApp, edited, screenshot copies
mediasift similar --threshold strict
mediasift review --kind similar --auto
mediasift apply --kind similar
mediasift bursts                 # shots seconds apart; nothing in them is removed by itself
mediasift report --kind similar --html similar.html
```

### The window

```
mediasift gui                    # or: python -m mediasift.gui
mediasift gui --language ar      # Arabic, right to left (default: the system's language)
```

The Overview page adds folders and runs the same jobs as the commands above; each kind of group
has a page with the list beside the files side by side, with synchronised zoom and the
differences in their details. Decisions are made with the keyboard; the History page shows what
was done and undoes it. Every job can be cancelled.

Keys on a review page: Left/Right the other files, K keep this one and mark the others to
remove, Shift+K keep this one only, R remove, U undecided, Down/J/Space the next group, Up/F
the previous one, Ctrl+Z / Ctrl+Y undo and redo a decision, +/- zoom. "Apply decisions…" shows
what would move before anything moves.

Global options go before the command: `--library PATH` (default: your data folder, or
`MEDIASIFT_HOME`), `--json` (one JSON document on stdout, `"schema": "mediasift/1"`; messages
and progress go to stderr), `--debug`, `-v`.

Exit codes: 0 done, 1 failure, 2 wrong usage, 3 done but some files had problems, 4 refused for
safety, 5 the library is in use by another MediaSift, 130 cancelled with Ctrl+C (what was
indexed so far is kept).

## License

MIT
