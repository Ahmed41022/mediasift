# Changelog

What changed for the people who use MediaSift. The newest version is at the top; dates are
year-month-day.

## 0.1.0 - 2026-12-25

The first version. What it does today:

- **Finds copies.** Identical files of any kind; pictures that were resized, recompressed, edited
  or sent through a messenger; bursts; whole videos in another size, format or frame rate; clips cut
  out of longer videos; songs and voice notes by their sound; songs with the same tags as a hint.
- **Suggests what to keep,** with the reason. The rules can be changed, and a preview shows what
  would change. Your own decision always wins.
- **Cleans up safely.** Nothing is deleted: files move to a quarantine folder, or to the Recycle Bin
  or Trash. You see what would move before it does, each file is checked again right before it moves,
  and every session can be undone.
- **Puts files in order.** Photos and videos by date, music by its tags, new files imported from a
  memory card or a folder. Lists missing and uneven music tags and proposes corrections.
- **A window and a command line** with the same functions. The window is in English and Arabic,
  shows copies side by side, plays videos together on one timeline, and lets you switch between two
  recordings at the same moment.
- **Decide on your phone:** a page in your own network, off until you turn it on.
- **Everything stays on your computer.** No account, no cloud, no connection to the internet.

Which file to take: `setup.exe` for 64-bit Windows 10 (version 1809 or newer) and Windows 11,
`AppImage` for Linux from the age of Ubuntu 22.04 on. The
[install steps](https://github.com/Ahmed41022/mediasift#install) say how to check it first.

Good to know:

- The installer is not signed, so Windows warns about it.
- This is an early version, tested with generated files and not yet on real people's libraries. Look
  at the plan before you apply it.
- Videos and music need ffmpeg, a separate free program that you install yourself.
- HEIC and RAW pictures are read, never written.
- Reading from hard disks and network folders was tuned with a model, not measured on real ones.
- Half a million files work, but need up to 1.7 GB of memory. It was made for about 100,000.
