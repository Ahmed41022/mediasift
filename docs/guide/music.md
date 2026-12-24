# Music and voice notes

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

These need [ffmpeg](videos.md#ffmpeg). `audio` lists three kinds of group:

- **Copies of one recording** (`--kind audio`), whatever the format, bit rate or tags. The file
  suggested to keep is a full one first; among those, lossless before lossy, then the better sound
  quality (128 kbit/s of Opus counts as more than 160 of MP3), then the fuller tags and a cover. A few
  seconds of each file are listened to, once: a FLAC made from a poor MP3 loses its place when another
  copy has the sound it lacks. A lossless file is still never marked for removal in favour of a lossy
  one by itself.
- **Copies of voice notes** (`--kind voice`): the original name and the older date win.
- **Hints from tags** (`--kind tags`): the same artist and title, but not found to be copies by their
  sound (a concert, another version). Nothing in them is ever marked for removal by itself.

A file that has a part of the recording the kept one lacks, or that only nearly sounds the same (an
instrumental, somebody talking over the song), is never marked for removal by itself either. It stays
with a "?" and the reason: listen to both, then use `review --set`. The same goes for some copies at
very low bit rates (AAC at 48 kbit/s and less). Read the plan before `apply --yes`: a voice you can
hardly hear can still pass for a copy.

## Putting songs in order

`music` moves songs to `TARGET/<template>`, by default
`{albumartist}/{album}/{track:02} {title}{ext}`; `{artist}`, `{disc}`, `{genre}`, `{release_year}`
and `{name}` work too. Sound files without an artist, album and title (voice notes, recordings) stay
where they are unless you add `--untagged`. `--root N` takes songs from one folder only. Only the
songs move: the dry run counts the folders where covers, lyrics or playlists would stay behind. As
with [organize](organize-import.md), nothing is overwritten, every move is logged first, and
`mediasift undo` puts the songs back.

## Tags

`tags` changes nothing: it lists songs without a title, artist, album or track number, names written
in several ways, and albums whose track numbers have gaps or repeat.

`tags --fix` proposes new text for two things: names stored in the wrong character set (Arabic that
shows as "ÝíÑæÒ"), and one name written in several ways (the most used spelling wins; when two are
used equally often it is a guess, so check it). Pick with `--only encoding`, `--only spelling` or
`--file ID`. With `--yes`, each file is replaced by a copy with the new tags, after checking that the
sound, the covers and every other tag are the same; a file that cannot be copied so exactly is left
alone and named with the reason. The originals go to the quarantine folder and `mediasift undo` brings
them back. Works for mp3, flac, m4a, m4b, ogg and opus files.
