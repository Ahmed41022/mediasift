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
4. `mediasift organize <a folder in your library>` (without `--yes` it only shows the plan) with the default template: check 30 dates against the photos (EXIF, WhatsApp names, screenshots) and that conflicts are shown.
5. The same with `--yes`, look at the folders, then `mediasift undo`: everything is back where it was.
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

## G7: a real music folder and real voice notes (phase 7)

Status: **pending manual test**

Needs ffmpeg. Use a **copy** of a part of your music (50 to 200 songs) and of some voice notes, not the originals.

1. Put in the copy: songs you have in several formats or bit rates, a live and a studio version of one song, an instrumental or karaoke version beside the full song, albums with an Arabic artist, a few old MP3s whose Arabic names look garbled, WhatsApp voice notes (some forwarded twice), and an `.ape` file if you have one (reading it was never tried on a real file).
2. `mediasift scan`, then `mediasift audio`: every copy is grouped with its original whatever the format; live and studio versions, and different songs, are not. Different voice notes of one person are never in a group together. The hints by tags may hold other versions: that is what they are for.
3. `mediasift review --kind audio --auto --explain`, then the same with `--kind voice` and `--kind tags`: the full song in the best quality is kept; a trimmed one never replaces it; instrumentals, close calls and everything under `tags` are left for you.
4. In the window (`mediasift gui`): open Similar sounds, play a group and switch between the files with the number keys while it plays. The switch keeps the place in the song, takes effect at once, and there are no clicks or gaps that disturb. Pause, jump in the waveform, change the page while it plays, close the window while it plays. Then remove a file that was just playing. Do this in English and in Arabic, and once with headphones plugged in or out while it plays. Listen for a click at the moment of a switch, and on Linux for crackling while the computer is busy: neither could be checked by the tests, which never open a sound device.
5. `mediasift tags`, then `mediasift tags --fix`: the proposed Arabic names are right. Add `--yes`, play the songs in your usual player, and look at their covers, comments and lyrics. Note how many files were refused and why.
6. `mediasift undo`: the old tags are back, and so are the dates of the files.
7. `mediasift music "<folder>"`: the plan makes sense, with one folder for each album. Add `--yes`, look at the result, then `mediasift undo`.
8. Write the number of songs, misses, wrong groups, refused files, the sound card or headphones used, and anything slow here.

## G8: does it keep the right file? (phase 8)

Status: **pending manual test**

Needs ffmpeg. Everything here works on a **copy** of some of your files; nothing has to be removed to judge the choices, so stop before `apply --yes` until you trust them.

1. Put in the copy: photos beside the versions you sent through WhatsApp or Telegram, edited versions, screenshots of photos, scans and downloads without camera data, raw files with their JPEGs; phone videos beside sent, trimmed, compressed and exported ones (HEVC and H.264); songs as FLAC and MP3, if you have one a FLAC that you suspect was made from an MP3, an old or quiet album beside its MP3 copies, and voice notes forwarded twice.
2. `mediasift scan`, then `mediasift similar`, `mediasift videos` and `mediasift audio`. Suggest with `mediasift review --kind similar --auto --explain`, and the same with `--kind similar_video` and `--kind audio`. Note how long each takes: pictures of one size are measured at full size, some videos are looked at and some songs are listened to.
3. Go through 50 groups, about 20 of pictures, 15 of videos and 15 of sounds, in the window. **Before** looking at the suggestion, say which file you would keep. Count: the same choice, another choice that is just as good, a wrong choice, and "left to you" that was right or needless.
4. For every wrong one, press W ("Why?") and write down the rule that decided and what is wrong about it. The gate asks for at least 45 of 50 the same or just as good, and **no** case where the clearly better file was marked for removal.
5. Look for these in particular: an honest soft or dark photo called less detailed than its copy; a genuine lossless album said to lack sound; a video original beaten by an enlarged or re-saved copy; a raw file or its JPEG marked for removal.
6. On the page Rules: prefer a folder of your own, try it, and compare the numbers and examples with what you expect. Save, suggest again, and check that your own decisions are untouched. Then go back to the built-in rules. Do it once in Arabic too.
7. Read the reasons and the page in the Arabic window: are they natural, and is anything still in English?
8. Write the counts, the wrong ones with their rule, the times and the number of files here.

## G9: the real library (phase 9)

Status: **pending manual test**

Scanning and searching change nothing on your disks, so this can run on the real library. Do not use `--yes` here. Use a library folder of its own (`--library`), and note the number of files, their total size and the kind of disk with every time you write down.

1. If you used an older version: make a copy of its library folder, then open that library once. The command line and the window say that it is being upgraded; note how long it takes.
2. `mediasift --library <folder> roots add <your folders>`, then `roots list`: the kind of disk is right for an SSD, a hard disk, a USB drive, a mapped network drive and a `\\server\share` path, as far as you have them. A USB drive should say unknown. Switch the server off, or pull the cable, and try `roots list` again: it answers within a few seconds.
3. `mediasift scan`, then the same again without changing anything. The second one is the rescan: under 60 seconds for 100,000 files on an SSD.
4. During the first scan and during `similar`, `videos` and `audio`, watch the memory of the program in the Task Manager (or `top`): it stays under 500 MB with up to 100,000 files. Note the highest number, and add up the ffmpeg processes separately.
5. Press Ctrl+C in the middle of each of these, and Cancel in the window: it stops within a second or two. Start it again: it goes on from what was already read.
6. In the window: open every page with groups. The first rows are there in under a second, also for the page with the most groups; scroll to the end, open the largest group, and go through it with Left and Right. Preview an Organize plan of everything, without applying it. Note anything that freezes.
7. On a hard disk or a network share, if you have one: time `dupes` and `similar` with the settings as they are, and with `workers = 8` under `[jobs]` in `config.toml`. Use a new library folder for each run, and restart the computer before each, because the system remembers files it has read. The settings as they are should be faster for `dupes`; for pictures it is open whether 2 readers are better than 8, so the numbers are wanted. For a USB hard disk, compare with `profile = "hdd"`.
8. Write the counts, times, memory and disks here, and anything that felt slow.

## G10: a real phone (phase 10)

Status: **pending manual test**

Needs a phone in the same Wi-Fi as the PC, at home. Use a library whose groups you may decide freely, or a copy.

1. `mediasift gui`, page Phone: it is off. Is the right network offered first? Turn it on. Windows may ask whether to allow Python in private networks: allow **private** only, and note the exact question. If you allowed nothing or the phone cannot connect, note what the page on the PC says.
2. Scan the QR code with the camera of the phone, in English and in Arabic: it opens the page, already connected. Press "New code" and type the address and the code by hand instead. Try a wrong code five times: the PC says that the code is no longer good.
3. Go through 20 groups on the phone: pictures, videos and sounds. Swipe, zoom with two fingers, mark, take back, keep only one. Is every mark there in the window of the PC a moment later, and the right one? Are the buttons in reach, the texts readable, the pictures sharp enough to judge? Do it once in Arabic, with the phone upright and on its side, light and dark.
4. While a long search runs on the PC, mark something: the phone says that the PC is working, and nothing is marked by itself later. Walk out of the Wi-Fi and back in, lock the phone for some minutes: it goes on, or asks to connect again.
5. On the PC, preview what would move, then mark something on the phone: the preview closes and says why.
6. "Disconnect" on the PC: the phone is back at the code. "Turn off": the page is gone from the phone, and opens no more. Close the window with a phone connected: it closes within a few seconds.
7. The same with the hotspot of the PC (Windows: Settings, Network and internet, Mobile hotspot) and the phone in it.
8. With an iPhone and an Android phone, if you have both. Write phone, browser, network, and anything slow, wrong or hard to read here.

## G12: installing on a clean PC (phase 12)

Status: **pending manual test**

Needs a Windows PC (10 or 11) that has never had Python or MediaSift, or a fresh virtual machine or Windows Sandbox, and a Linux desktop if you have one. Take the files from a draft release, or from the artifacts of a run of "Release" started by hand on GitHub. Use made-up or copied pictures.

1. Download the installer with the browser of that PC. Windows will warn that it does not know it. Follow README: compare the SHA-256, then "More info", "Run anyway". Note the exact words, and whether the browser or the virus scanner says something as well.
2. Install with the settings as they are: no question for an administrator. Read every page in English, then once in Arabic: right to left, nothing cut, natural Arabic?
3. Start it from the Start menu: how long does the first start take? The icon is right in the Start menu, on the taskbar and in the window. Add a folder, scan, find similar pictures (some HEIC and RAW among them), suggest, apply, undo.
4. Open Similar videos without ffmpeg: is it clear what to do? Do what it says (`winget install Gyan.FFmpeg`), start MediaSift again: videos work.
5. Turn on the Phone page: Windows now asks about "MediaSift". Allow private networks only.
6. Open "About", then the notices: can they be read?
7. Install again with "add to the PATH" ticked, with the window still open: it asks you to close it. Then `mediasift doctor` in a new terminal says that everything is there.
8. Uninstall from the Settings of Windows: it says what stays. The Start menu entry is gone; `%LOCALAPPDATA%\mediasift` and the quarantine folders are still there. Install again: your library is there again.
9. At 125 and 150 percent scaling, and on a small laptop screen: every page fits.
10. On Linux: the AppImage starts by a double click after it was allowed to run, with the right icon; `./MediaSift-...AppImage doctor` finds the system's ffmpeg and a program that plays sound. Note the distribution and whether FUSE was missing.
11. Write the systems, times, warnings and anything odd here.

Signing the installer would take most of the warnings away. It needs a certificate, so an account and money: `packaging/windows/build.ps1` has a parameter for it.
