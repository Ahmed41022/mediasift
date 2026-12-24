# Organizing and importing

For songs by artist and album, see [music](music.md).

## Organizing

```
mediasift organize ~/Photos/Sorted           # dry run: every move as "source -> destination"
mediasift organize ~/Photos/Sorted --yes     # move the files; mediasift undo puts them back
mediasift organize ~/Photos/Sorted --template "{year}/{month:02}/{name}{ext}" --type image
mediasift dates ~/Photos/IMG_0042.jpg        # the date organizing would use, and where it comes from
```

Files are moved to `TARGET/<template>`, named from the date they were taken: the camera's own time
(EXIF, or a video's creation time), then a date in the file name, then the modified time. The dry run
shows each date with its source, marks a file whose name says another day than its metadata, and marks
a name that had to be changed (characters Windows refuses, reserved names, too long, a name already
taken gets a number). Nothing is overwritten or deleted, every move is logged first, and the folder
must be inside one of your folders.

Fields: `{year}` `{month:02}` `{day:02}` `{hour:02}` `{minute:02}` `{second:02}` `{name}` `{ext}`
`{type}` `{make}` `{model}` `{camera}` `{root}` `{counter:03}`. `--root N` and
`--type image|video|audio` can be repeated.

The window has an Organize page with the same steps: choose the folder, edit the template (it is
checked as you type), Preview, then "Organize…". The History page shows it as "Organizing into ..."
and Undo puts the files back where they were.

## Importing

```
mediasift import /media/card ~/Photos/Imported          # dry run: every new file as "source -> destination"
mediasift import /media/card ~/Photos/Imported --yes    # copy the new files; mediasift undo takes them back
mediasift import /media/card ~/Photos/Imported --template "{year}/{month:02}/{name}{ext}" --type image
```

SOURCE is a folder outside your library (a memory card, a phone mounted as a drive, any folder) and
TARGET a folder inside one of yours. Files whose content the library already has, and repeats inside
the source, are skipped and listed with the file they match. The rest are copied to
`TARGET/<template>`, named from the date they were taken, as `organize` does. The dry run shows the
date and where it came from, the known content, the folders it did not look into and what it refuses,
then the number and total size of the new files.

The source is only read: every copy is checked and logged first, nothing is overwritten, and a full
disk or an unplugged card stops the import with a message. Run it again to go on; it copies only what
is left. `mediasift undo` moves the copies to the quarantine folder and never touches the source.

Exit codes: 3 when something was not copied or the import stopped, 4 when the source or the folder is
refused (a source inside your library, a folder outside it), 2 for a bad template, 130 when
cancelled.

The window has an Import page: choose the source and the folder, edit the template, Preview (the
table and the known content under it), then "Import…". The History page shows it as
"Importing from ..." and Undo takes the copies back.
