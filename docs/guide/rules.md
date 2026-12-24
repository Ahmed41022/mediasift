# Which file is suggested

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
quality that is off says what that can cost.

`--prefer`, `--avoid` and `--neutral` place a folder: a name (`Camera`), a pattern (`WhatsApp*`) or a
path (`Photos/Saved`). `--folders-first` puts your folders before quality, and `--quality-first` puts
it back. Every option but `--kind`, `--reset` and `--preview` can be repeated.

`--preview` says how many groups would keep another file, and shows some, without saving anything; it
may have to measure files first, as `review --auto` does. Changing rules never changes a decision by
itself: run `review --auto` again. Your own decisions always win, and so does what protects files:
files in read-only folders, the full video beside its clips, and everything the suggestions leave for
you to decide. `review --explain` lists, for each file, every rule that tells it from the kept one.

The changes are in `rules.json` beside [config.toml](settings.md). Folders placed there win over the
lists `prefer_folders` and `avoid_folders` under `[keeper]` in `config.toml`, which replace the
built-in ones for every kind. If `rules.json` is damaged, or from a newer version, nothing is
suggested and the message says what to do.

## In the window

The Rules page has the same. What you change there is a draft: "Try" shows which groups would keep
another file, "Save" stores it, and you are asked before the window closes on a draft that is not
saved. A folder you choose there counts with everything below it. In a name you type, `*` and `?`
stand for any text and any one letter, and `[` is an ordinary character. On the review pages the
button "Why?" (key W) shows what the rules say about each file of a group.
