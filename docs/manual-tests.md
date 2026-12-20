# Manual tests

Gates that need real media, a real PC setup or a phone. Automated tests cover everything else.
Status is one of: **pending manual test**, **passed** (date, notes), **failed** (date, notes).

Before any manual test: work on a **copy** of a folder, or a folder you have a backup of. MediaSift never deletes, but a test is a test.

## G1: scan a real folder (phase 1)

Status: **pending manual test**

1. `pip install -e ".[heic,raw]"` in a fresh virtual environment.
2. `mediasift roots add "<a copy of a photo folder>"`, then `mediasift scan`.
   Expect: a summary with counts per media type, no traceback, exit code 0 or 3 (3 = some files had problems; they are listed).
3. Run `mediasift scan` again. Expect: "0 hashed", and it is much faster.
4. Rename a photo and move another to a subfolder, then scan. Expect: "moved 2", no new or missing files.
5. `mediasift dupes`. Spot-check three groups by opening the files: they must be identical.
6. `mediasift stats` and `mediasift report --html report.html`: open the report in a browser; Arabic names display correctly.
7. Unplug a USB drive that is a root (or rename the root folder), scan. Expect: "root unreachable", and its files are not reported missing.

## G2: safe actions on a real PC (phase 2)

Status: **pending manual test**

1. On a copy with known duplicates: `mediasift review --auto`, then `mediasift apply` (dry run). Expect: a plan with space freed; nothing changes on disk.
2. `mediasift apply --yes`. Expect: duplicates are in `.mediasift-quarantine` inside the root; one copy of each group stays.
3. `mediasift undo`. Expect: every file back with the same name, content and modified time.
4. Repeat 2 and 3 with `--to trash`:
   - Windows: the files appear in the Recycle Bin, and undo takes them out again.
   - Linux: the same with the desktop Trash.
5. Repeat on a USB stick (FAT32/exFAT): `--to trash` must refuse with a clear message (no hard links there); quarantine works.
6. Repeat on a network share: trash must refuse; quarantine works.
7. Mark a file read-only, apply: it is skipped with "read-only".
8. Edit a file after scanning, then apply: it is skipped with "changed since the scan".

## G3: near-duplicate photos (phase 3)

Status: **pending manual test**

1. On a copy of a real photo folder that holds WhatsApp copies, resized exports and screenshots of photos: `mediasift similar`.
2. Look through 30 groups: count the groups with a photo that does not belong (precision) and note known pairs that were missed (recall).
3. `mediasift bursts`: groups of shots taken seconds apart; none is marked for removal automatically.
4. Write the counts here, with the threshold used.

## G4: review in the window (phase 4)

Status: **pending manual test**

1. `pip install -e ".[gui]"`, then `mediasift gui` on a library made from a copy of a real photo folder (scan, find duplicates and similar pictures from the Overview page).
2. Review 50 real groups with the keyboard only, in English: keep / remove / next, and undo a decision with Ctrl+Z. Note anything slow (over a second to show a group), wrong or unclear.
3. Compare view: zoom and pan one picture; the others follow to the same place. The metadata differences match what you see.
4. Apply to the quarantine, check the files are in `.mediasift-quarantine`, then undo from the History page and check every file is back.
5. Switch to Arabic and review 50 more groups: the whole window is right to left, nothing is left in English except paths and file names, and paths inside sentences read correctly.
6. Write the time taken, problems found and the screen size here.

Run on generated media (2026-12-02, Windows 11, real window, 2250×1425): 195 generated
files (40 originals with WhatsApp, resized and recompressed copies, 15 plain copies, 5 bursts)
gave 15 exact, 45 similar and 5 burst groups. 54 groups reviewed by keyboard in English (median
47 ms to show the next group, max 63 ms) and 40 in Arabic (median 62 ms, right to left).
Applied 150 files to the quarantine and undid them from the History page: the tree came back
exactly (paths and SHA-256). Found and fixed: stored times were shown in UTC instead of local
time. This does not replace the real-photo check above; the status stays pending.

## G5: organize and import from a real phone and SD card (phase 5)

Status: **pending manual test**

1. Connect a phone (USB, as a drive or MTP folder copied first) and an SD card from a camera.
2. `mediasift import` from each into the library folder: only new files are copied, files already in the library are skipped, and the counts match what the card holds.
3. Unplug the card in the middle of an import, plug it back and run it again: it continues, nothing is copied twice, nothing is half-written.
4. `mediasift organize --dry-run` with the default template: check 30 dates against the photos (EXIF, WhatsApp names, screenshots) and that conflicts are shown.
5. `mediasift organize --yes`, look at the folders, then `mediasift undo`: everything is back where it was.
6. Write the phone model, card size, file counts and anything wrong here.

## G6: real WhatsApp clips, phone videos and Live Photos (phase 6)

Status: **pending manual test**

Needs ffmpeg (`ffmpeg -version`; or set `[tools] ffmpeg` and `ffprobe` in the library's `config.toml`).

1. Put a folder of real phone videos in a library: some sent through WhatsApp (re-encoded copies of videos you also have in full), some trimmed in the phone's editor, a few screen recordings, and an iPhone Live Photo export (`IMG_1234.HEIC` + `IMG_1234.MOV`) if you have one.
2. `mediasift scan`, then `mediasift videos` and `mediasift clips`: every WhatsApp copy is grouped with its original; every trimmed part is listed as a clip of the full video with a range within about a second of where it really is; nothing unrelated is grouped. Note any "sound only" members and whether they really are the same video.
3. `mediasift review --kind similar_video --auto --explain` (and `--kind video_clip`): the kept copy is the full-quality original; sound-only members and clips are left for you to decide.
4. In the window (`mediasift gui`): the Similar videos and Clips pages, play a group in step, check a clip shows the same moment as the long video, in English and in Arabic.
5. Remove one Live Photo still through a duplicate group: its `.MOV` goes with it; `mediasift undo` brings both back.
6. Write the phone models, the number of videos, misses, false groups and anything slow here.
