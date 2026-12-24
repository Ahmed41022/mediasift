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

### Rules: which file is suggested

```
mediasift rules                  # what you changed, for every kind of group
mediasift rules --kind similar   # every rule in the order it applies, in plain words
mediasift rules --kind similar --prefer "Family album" --set name=low --preview
mediasift rules --kind similar --prefer "Family album" --set name=low
mediasift rules --kind similar --reset
mediasift review --kind similar --auto --explain
```

Each kind of group has its own rules. Some apply in order, each before everything after it (the
quality of videos and sounds): these can be `off`, `normal` or `first`. The others are weighed
together: `off`, `low`, `normal` or `high`. `normal` is always the built-in rule, and a rule of
quality that is off says what that can cost. `--prefer`, `--avoid` and `--neutral` place a folder:
a name (`Camera`), a pattern (`WhatsApp*`) or a path (`Photos/Saved`). `--folders-first` puts
your folders before quality.

`--preview` says how many groups would keep another file, and shows some, without saving
anything; it may have to measure files first, as `review --auto` does. Changing rules never
changes a decision by itself: run `review --auto` again. Your own decisions always win, and so
does what protects files: files in read-only folders, the full video beside its clips, and
everything the suggestions leave for you to decide. `review --explain` lists, for each file,
every rule that tells it from the kept one.

The changes are in `rules.json` beside `config.toml`. Folders placed there win over the lists
`prefer_folders` and `avoid_folders` under `[keeper]` in `config.toml`, which replace the built-in
ones for every kind. If `rules.json` is damaged, or from a newer version, nothing is suggested and
the message says what to do.

The window has the same on its Rules page. What you change there is a draft: "Try" shows which
groups would keep another file, "Save" stores it, and you are asked before the window closes on a
draft that is not saved. A folder you choose there counts with everything below it. In a name you
type, `*` and `?` stand for any text and any one letter, and `[` is an ordinary character.
On the review pages the button "Why?" (key W) shows what the rules say about each file of a group.

### Videos

```
mediasift videos                 # copies of whole videos: re-encoded, scaled, re-muxed, other frame rate
mediasift videos --threshold strict
mediasift clips                  # clips cut out of longer videos, with where they are (0:12–0:27)
mediasift review --kind similar_video --auto --explain
mediasift review --kind video_clip --auto
mediasift apply --kind similar_video
mediasift report --kind video_clip --csv clips.csv
```

Video needs **ffmpeg** (ffmpeg and ffprobe), a separate free program that MediaSift runs but
does not include: install it from [ffmpeg.org](https://ffmpeg.org/download.html) or your
system's packages (`winget install Gyan.FFmpeg`, `apt install ffmpeg`). It is looked for on PATH;
to use another one, set it in the library's `config.toml`:

```
[tools]
ffmpeg = "C:/Tools/ffmpeg/bin/ffmpeg.exe"
ffprobe = "C:/Tools/ffmpeg/bin/ffprobe.exe"
```

Without it, `videos`, `clips` and `audio` say so and find nothing (exit code 0), and `stats`
lists the videos and sound files that could not be read; everything else works, and exact copies
are still found by `dupes`. ffmpeg only ever opens your own local files.

- A **copy** shows the same video from start to end. The best one is suggested as the keeper:
  one with its sound before a silent one, then the larger picture, the smoother motion, HDR
  colour, the better bit rate (made comparable between codecs), and the camera's own facts.
  An enlarged copy gains nothing by its size: where the numbers leave a doubt, three frames
  are looked at. A copy that is longer than the kept one, or has sound or a larger picture
  that the kept one lacks, is left for you to decide.
- A copy marked **sound only** has the same sound over its whole length but another picture:
  a mirrored or filtered re-upload, or a different video under the same song. It is never
  marked for removal by itself: look at it and decide.
- A **clip** is a part of a longer video (a piece someone cut out and shared), shown with its
  place in the long one. The long video is kept and clips are never marked for removal by
  themselves; `review --set` decides one.

`review --explain` adds, under each file, how it matched, what is known of its quality (size,
frame rate, codec, bit rate) and what the rules say about it. `apply` lists a Live Photo's movie as "goes with" its
still: the two halves are removed together or not at all.

### Music and voice notes

```
mediasift audio                  # copies of songs and voice notes, by their sound
mediasift review --kind audio --auto --explain
mediasift apply --kind audio
mediasift review --kind voice --auto
mediasift review --kind tags     # maybe the same song, by its tags only: you decide
mediasift tags                   # what is missing or uneven in the tags
mediasift tags --fix             # dry run: proposed fixes, old text beside new; add --yes
mediasift music ~/Music/Sorted   # dry run: songs by artist and album; add --yes to move them
```

These need ffmpeg too (see Videos). `audio` lists three kinds of group:

- **Copies of one recording** (`--kind audio`), whatever the format, bit rate or tags. The file
  suggested to keep is a full one first; among those, lossless before lossy, then the better
  sound quality (128 kbit/s of Opus counts as more than 160 of MP3), then the fuller tags and a
  cover. A few seconds of each file are listened to, once: a FLAC made from a poor MP3 loses its
  place when another copy has the sound it lacks. A lossless file is still never marked for
  removal in favour of a lossy one by itself.
- **Copies of voice notes** (`--kind voice`): the original name and the older date win.
- **Hints from tags** (`--kind tags`): the same artist and title, but not found to be copies by
  their sound (a concert, another version). Nothing in them is ever marked for removal by
  itself.

A file that has a part of the recording the kept one lacks, or that only nearly sounds the same
(an instrumental, somebody talking over the song), is never marked for removal by itself either.
It stays with a "?" and the reason: listen to both, then use `review --set`. The same goes
for some copies at very low bit rates (AAC at 48 kbit/s and less). Read the plan before
`apply --yes`: a voice you can hardly hear can still pass for a copy.

`music` moves songs to `TARGET/<template>`, by default
`{albumartist}/{album}/{track:02} {title}{ext}`; `{artist}`, `{disc}`, `{genre}`,
`{release_year}` and `{name}` work too. Sound files without an artist, album and title (voice
notes, recordings) stay where they are unless you add `--untagged`. Only the songs move: the dry
run counts the folders where covers, lyrics or playlists would stay behind. As with `organize`,
nothing is overwritten, every move is logged first, and `mediasift undo` puts the songs back.
`tags` changes nothing: it lists songs without a title, artist, album or track number, names
written in several ways, and albums whose track numbers have gaps or repeat.

`tags --fix` proposes new text for two things: names stored in the wrong character set (Arabic
that shows as "ÝíÑæÒ"), and one name written in several ways (the most used spelling wins; when
two are used equally often it is a guess, so check it). Pick with `--only encoding`, `--only
spelling` or `--file ID`. With `--yes`, each file is replaced by a copy with the new tags, after
checking that the sound, the covers and every other tag are the same; a file that cannot be copied
so exactly is left alone and named with the reason. The originals go to the quarantine folder and
`mediasift undo` brings them back. Works for mp3, flac, m4a, m4b, ogg and opus files.

### Organizing

```
mediasift organize ~/Photos/Sorted           # dry run: every move as "source -> destination"
mediasift organize ~/Photos/Sorted --yes     # move the files; mediasift undo puts them back
mediasift organize ~/Photos/Sorted --template "{year}/{month:02}/{name}{ext}" --type image
mediasift dates ~/Photos/IMG_0042.jpg        # the date organizing would use, and where it comes from
```

Files are moved to `TARGET/<template>`, named from the date they were taken: the camera's own
time (EXIF, or a video's creation time), then a date in the file name, then the modified time.
The dry run shows each date with its source, marks a file whose name says another day than its
metadata, and marks a name that had to be changed (characters Windows refuses, reserved names,
too long, a name already taken gets a number). Nothing is overwritten or deleted, every move is
logged first, and the folder must be inside one of your folders. Fields: `{year}` `{month:02}`
`{day:02}` `{hour:02}` `{minute:02}` `{second:02}` `{name}` `{ext}` `{type}` `{make}` `{model}`
`{camera}` `{root}` `{counter:03}`. `--root N` and `--type image|video|audio` can be repeated.

The window has an Organize page after the review pages with the same steps: choose the folder, edit the
template (it is checked as you type), Preview, then "Organize…". The History page shows it as
"Organizing into ..." and Undo puts the files back where they were.

### Importing

```
mediasift import /media/card ~/Photos/Imported          # dry run: every new file as "source -> destination"
mediasift import /media/card ~/Photos/Imported --yes    # copy the new files; mediasift undo takes them back
mediasift import /media/card ~/Photos/Imported --template "{year}/{month:02}/{name}{ext}" --type image
```

SOURCE is a folder outside your library (a memory card, a phone mounted as a drive, any folder)
and TARGET a folder inside one of yours. Files whose content the library already has, and
repeats inside the source, are skipped and listed with the file they match; the rest are copied
to `TARGET/<template>`, named from the date they were taken, as `organize` does. The dry run
shows the date and where it came from, the known content, the folders it did not look into and
what it refuses, then the number and total size of the new files. The source is only read: every
copy is checked and logged first, nothing is overwritten, and a full disk or an unplugged card
stops the import with a message. Run it again to go on; it copies only what is left. `mediasift
undo` moves the copies to the quarantine folder and never touches the source. Exit codes: 3 when
something was not copied or the import stopped, 4 when the source or the folder is refused
(a source inside your library, a folder outside it), 2 for a bad template, 130 when cancelled.

The window has an Import page after Organize: choose the source and the folder, edit the
template, Preview (the table and the known content under it), then "Import…". The History page
shows it as "Importing from ..." and Undo takes the copies back.

### Hard disks, SSDs and network folders

MediaSift asks the system what each folder is stored on and reads accordingly: up to eight files
at a time from an SSD, one at a time from a hard disk (two when they are pictures, so that one
is decoded while the next is read), and four from a network folder. Several disks are read at the
same time, each at its own pace. What is found is the same in every case, only the speed differs.

`mediasift roots list` shows what was found for each folder. USB drives and virtual machines often
do not tell, and macOS is not asked yet: such a folder is an "unknown disk" and is read like an
SSD. If yours is a hard disk, or the answer is wrong, say so in the library's `config.toml`:

```
[jobs]
profile = "hdd"    # "auto" (the default), "ssd", "hdd" or "network", for all folders
workers = 0        # a number above 0 wins over the profile: so many files at a time
```

Sound and video are decoded as many at a time as on an SSD, since decoding takes far longer than
reading. These numbers were chosen with a **model** of a hard disk and of a network folder (in the
model one reader hashes files about 2.5 times as fast as eight). They have not been measured on a
real hard disk or network folder yet.

### Large libraries

MediaSift is built to stay usable with 100,000 files. On one PC with an SSD, 100,000 small files were
scanned in 37 seconds and scanned again in 8. In a made-up library of that size the searches took
between 5 seconds (exact copies) and about a minute (clips), and the pages of the window opened in about
half a second. The first search also has to read and decode your files, which takes far longer than
that and depends on their size; it is done once for each file, and can be stopped and continued.

Half a million files work too, but need up to 1.7 GB of memory and more patience. Searching again
after adding files compares the whole library again. A library made by an older version is upgraded
the first time it is opened, which may take a minute.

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
what would move before anything moves. A group of more than nine files shows nine at a time, and
Left/Right go on to the others; K marks all the others, also those not shown.

The Similar videos and Clips pages work the same way, with a Find button for their search.
The videos of a group play side by side on one timeline: the same moment in every copy, and
for a clip the long video at the clip's place beside it, with the clip's range marked on the
timeline. Back and Forward step half a second; Space plays and pauses (Down/J go to the next
group there). Playing shows a few pictures a second that ffmpeg decodes, without sound: the
window's Qt has no video player. A copy that matched by its sound only is marked as such, the
list shows each video's length and each clip's range, and the details table compares length,
resolution, frame rate, codecs, bit rate, rotation and the file a video goes with (a Live
Photo's photo). Without ffmpeg the pages say so and how to set it up.

Sound files have three pages, filled by one search: Similar sounds, Voice notes, and Same tags.
The last one holds only hints (the same artist and title, another sound), and nothing there is
ever marked for removal by itself. The files of a group have their waveforms under each other
on one timeline, placed so that the same moment of the recording is at the same place. Space
plays and pauses, 1 to 9 (or Left/Right) switch to another file at the same moment without a
gap, and a click on a waveform moves there. What needs a pair of ears before deciding is said
beside the player, and each file's peak level is shown, as the louder of two copies easily
seems the better one. Playing goes through Windows itself, or on Linux through `pw-play`,
`paplay` or `aplay`, whichever is there first; without one the waveforms and the position still
work and a line says why nothing is heard.

Organize has a choice between photos and videos (by date) and music (by tags, with a template of
its own). It says how many folders keep covers or lyrics behind, and leaves files without tags
where they are unless told otherwise. The Tags page lists missing and uneven tags and proposes
fixes, old text beside new, none ticked at the start. The originals of fixed files go to the
quarantine folder, and Undo on the History page brings them back.

Global options go before the command: `--library PATH` (default: your data folder, or
`MEDIASIFT_HOME`), `--json` (one JSON document on stdout, `"schema": "mediasift/1"`; messages
and progress go to stderr), `--debug`, `-v`.

Exit codes: 0 done, 1 failure, 2 wrong usage, 3 done but some files had problems, 4 refused for
safety, 5 the library is in use by another MediaSift, 130 cancelled with Ctrl+C (what was
indexed so far is kept).

### On your phone

The page Phone of the window lets you go through the groups on your phone, on the sofa. Turn it on,
scan the QR code with the phone's camera (or type the address and the code), and mark files to keep
or to remove. Nothing is installed on the phone, and nothing goes through the internet.

- **The phone only decides.** Files move when you choose "Apply decisions…" on the PC, after you have
  seen the preview. The phone cannot do that, nor search, change settings or read anything but the
  groups. It gets reduced pictures without place, date or camera, never the files.
- **Off until you turn it on,** and off again when you close the window or after an hour without use.
  A code connects one phone, for five minutes. "Disconnect" on the PC ends it at once.
- **Use it at home, or on the hotspot of your PC, not in a public Wi-Fi.** The connection is not
  encrypted: somebody in the same network who knows how could see the pictures you look at.

Windows may ask once whether Python may be reached in private networks. The phone needs that; public
networks can stay off. Sounds can be compared on the PC only.

## License

MIT
