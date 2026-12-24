# Videos

```
mediasift videos                 # copies of whole videos: re-encoded, scaled, re-muxed, other frame rate
mediasift videos --threshold strict
mediasift clips                  # clips cut out of longer videos, with where they are (0:12–0:27)
mediasift review --kind similar_video --auto --explain
mediasift review --kind video_clip --auto
mediasift apply --kind similar_video
mediasift report --kind video_clip --csv clips.csv
```

## ffmpeg

Video needs **ffmpeg** (ffmpeg and ffprobe), a separate free program that MediaSift runs but does
not include: install it from [ffmpeg.org](https://ffmpeg.org/download.html) or your system's packages
(`winget install Gyan.FFmpeg`, `apt install ffmpeg`). It is looked for on PATH. To use another one,
set it in the library's [config.toml](settings.md):

```
[tools]
ffmpeg = "C:/Tools/ffmpeg/bin/ffmpeg.exe"
ffprobe = "C:/Tools/ffmpeg/bin/ffprobe.exe"
```

Without it, `videos`, `clips` and `audio` say so and find nothing (exit code 0), and `stats` lists the
videos and sound files that could not be read. Everything else works, and exact copies are still found
by `dupes`. ffmpeg only ever opens your own local files.

## What the groups mean

- A **copy** shows the same video from start to end. The best one is suggested as the keeper: one with
  its sound before a silent one, then the larger picture, the smoother motion, HDR colour, the better
  bit rate (made comparable between codecs), and the camera's own facts. An enlarged copy gains
  nothing by its size: where the numbers leave a doubt, three frames are looked at. A copy that is
  longer than the kept one, or has sound or a larger picture that the kept one lacks, is left for you
  to decide.
- A copy marked **sound only** has the same sound over its whole length but another picture: a
  mirrored or filtered re-upload, or a different video under the same song. It is never marked for
  removal by itself: look at it and decide.
- A **clip** is a part of a longer video (a piece someone cut out and shared), shown with its place in
  the long one. The long video is kept and clips are never marked for removal by themselves;
  `review --set` decides one.

`review --explain` adds, under each file, how it matched, what is known of its quality (size, frame
rate, codec, bit rate) and what the rules say about it. `apply` lists a Live Photo's movie as "goes
with" its still: the two halves are removed together or not at all.
