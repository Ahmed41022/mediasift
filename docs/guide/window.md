# The window

Start MediaSift from the Start menu or the AppImage. From source:

```
mediasift gui                    # or: python -m mediasift.gui
mediasift gui --language ar      # Arabic, right to left (default: the system's language)
```

The language can also be changed in the Language menu.

![The Overview page: buttons to add folders, scan and search, the folders of the library and the number of groups found](../images/overview.png)

The **Overview** page adds folders and runs the same jobs as the commands. Each kind of group has a
page with the list beside the files side by side, with synchronised zoom and the differences in
their details. Decisions are made with the keyboard. The **History** page shows what was done and
undoes it. Every job can be cancelled.

## Keys on a review page

| Key | What it does |
| --- | --- |
| Left, Right | the other files of the group |
| K | keep this one and mark the others to remove |
| Shift+K | keep this one and leave the others as they are |
| R | remove |
| U | undecided |
| W | why: what the rules say about each file |
| Down, J | the next group |
| Up, F | the previous group |
| Space | the next group; on video and sound pages, play and pause |
| 1 to 9 | on sound pages, switch to that file |
| Ctrl+Z, Ctrl+Y (or Ctrl+Shift+Z) | undo and redo a decision |
| + and - | zoom |

"Apply decisions…" shows what would move before anything moves. A group of more than nine files
shows nine at a time. Left and Right go on to the others, and K marks all the others, also those not
shown.

After you apply, the finished groups leave the pages and the numbers go down. They are only hidden:
Undo on the History page brings the files, the groups and your decisions back. The same goes for files
that a scan does not find, for example on a drive that is not connected, for folders you turned off,
and for files that changed since the search. Search again after adding files or changing some.

![Similar pictures: the groups on the left, the files of one group side by side, and a table of their differences](../images/similar-pictures.png)

## Videos and clips

The Similar videos and Clips pages work the same way, with a Find button for their search. The videos
of a group play side by side on one timeline: the same moment in every copy, and for a clip the long
video at the clip's place beside it, with the clip's range marked on the timeline. Back and Forward
step half a second. Playing shows a few pictures a second that ffmpeg decodes, without sound: the
window's Qt has no video player.

A copy that matched by its sound only is marked as such. The list shows each video's length and each
clip's range. The details table compares length, resolution, frame rate, codecs, bit rate, rotation
and the file a video goes with (a Live Photo's photo). Without ffmpeg the pages say so and how to set
it up.

![Similar videos: one video and two copies of it side by side, with Back, Play and Forward below](../images/similar-videos.png)

## Sounds

Sound files have three pages, filled by one search: **Similar sounds**, **Voice notes** and **Same
tags**. The last one holds only hints (the same artist and title, another sound), and nothing there is
ever marked for removal by itself. The files of a group have their waveforms under each other on one
timeline, placed so that the same moment of the recording is at the same place. Space plays and
pauses, 1 to 9 (or Left and Right) switch to another file at the same moment without a gap, and a
click on a waveform moves there.

What needs a pair of ears before deciding is said beside the player. Each file's peak level is shown,
as the louder of two copies easily seems the better one. Playing goes through Windows itself, or on
Linux through `pw-play`, `paplay` or `aplay`, whichever is there first. Without one the waveforms and
the position still work and a line says why nothing is heard.

![Similar sounds: three copies of a song with their waveforms under each other](../images/similar-sounds.png)

## Organize, Import and Tags

**Organize** has a choice between photos and videos (by date) and music (by tags, with a template of
its own). It says how many folders keep covers or lyrics behind, and leaves files without tags where
they are unless told otherwise. **Import** copies what is new from a card or a folder. Both are
described in [organizing and importing](organize-import.md).

The **Tags** page lists missing and uneven tags and proposes fixes, old text beside new, none ticked
at the start. The originals of fixed files go to the quarantine folder, and Undo on the History page
brings them back.

## History

![The History page: two removals to the quarantine folder, with an Undo button](../images/history.png)

## Rules, Phone, About

The **Rules** page is described in [which file is suggested](rules.md), and the **Phone** page in
[your phone](phone.md). **About** shows the version, the licence and the notices of the libraries.

The window is also in Arabic, right to left:

![The similar pictures page in Arabic, laid out from right to left](../images/similar-pictures-arabic.png)
