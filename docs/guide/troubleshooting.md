# Troubleshooting

## Ask the program first

```
mediasift doctor
mediasift doctor --window
```

It says the version, the library folder, whether HEIC and RAW pictures can be read, where ffmpeg is,
how sound is played and whether the window loads, and what to do about what is missing. It changes
nothing. A missing optional part is not an error (exit code 0); a part that is there but does not work
is (exit code 1). `--window` also opens every page of the window, unseen.

## ffmpeg is not found

Install it (see [videos](videos.md#ffmpeg)), then open a new terminal or restart MediaSift, so that the
new PATH is seen. Or give the two paths under `[tools]` in [config.toml](settings.md). A path you give
must exist: MediaSift does not fall back to PATH.

## HEIC or RAW pictures are not read

The installer and the AppImage include the libraries for both. From source, install them:
`pip install ".[heic,raw]"`, then `mediasift scan` again.

## Cloud files are not looked at

A file whose content is not on this disk (for example "online only" in OneDrive) is never opened, as
that could start a download. Make it available offline, then scan again.

## A file was not moved

Another program may have the file open, or it is read-only, or it changed since the scan. The result
names each file and why, and the exit code is 3. Nothing was lost. Close the program that has it,
run `mediasift scan` if the file changed, and apply again.

## The installer refuses the folder, or says that MediaSift is running

Close MediaSift, its window and any command that still runs, before you update it. The installer never
closes it by itself, as it may be moving files.

The installer also refuses a folder that already has something with the name of one of its own files
or folders, such as `_internal`, that it did not put there. Choose a new folder. This can happen after
uninstalling when you had put files of your own into `_internal`: they are left there.

## The library is in use

Only one MediaSift writes to a library at a time (exit code 5). Close the other window or wait for the
other command. The message names the process. Do not delete `library.lock` to get past it.

A library made by a newer version is also refused: use that version, or a later one.

## A setting is damaged

A mistake in `config.toml` is reported with the file and the key, and the library is not opened until it is
corrected. To go back to the defaults, rename the file. A damaged `rules.json` stops suggestions only;
the message says what to do.

## The drive was replaced

A scan refuses a folder whose drive changed, because an unplugged drive would look like every file was
deleted. If you replaced or reformatted the drive on purpose, run
`mediasift roots accept-volume <number>` with the number from `roots list`.

## Where the quarantine is, and how to empty it

Removed files are in `.mediasift-quarantine` inside each of your folders, one folder for each session,
in the same places as before. On Windows the folder is hidden: show hidden items to see it. Each
session has a `manifest.jsonl` that says where every file came from.

MediaSift never empties it. When you are sure, delete a session folder, or the whole quarantine folder,
yourself in your file manager. After that those sessions can no longer be undone.

## Uninstalling, and what stays

- Windows: Settings, Apps, MediaSift, Uninstall.
- Linux AppImage: delete the file.
- From source: `pip uninstall mediasift`.

This removes the program only. These stay, and you can delete them yourself:

- the [library folder](settings.md), with your decisions and history;
- the quarantine folders inside your folders, with the files you removed. Undo or look through them
  before you delete them;
- if you used the phone page on Windows, the firewall rule Windows made when you allowed it.
