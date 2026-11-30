# Decisions

Add only. Never rewrite past entries.

| Date | Decision | Options considered | Why | Task / PR |
|---|---|---|---|---|
| 2026-11-25 | The plan was written from the planning prompt and work started without a separate approval round | wait for approval; start | the owner chose "write it, start building" | plan |
| 2026-11-25 | Public GitHub repository, commits under the GitHub noreply address | private; local only | owner's choice | plan |
| 2026-11-25 | Default removal is quarantine, Recycle Bin / Trash is opt-in | bin by default | Windows can silently delete for good when the bin is full, disabled or unsupported; a same-volume rename always undoes | plan A6 |
| 2026-11-25 | Guard hard link around every Recycle Bin move | trust the shell; own `$Recycle.Bin` writer | a lost file is recoverable from the guard before it is released | plan 1.6 |
| 2026-11-25 | BLAKE2b-256 from the standard library for content hashes | BLAKE3, xxHash, SHA-256 | no dependency, disk is the bottleneck, collision-resistant | plan 2 |
| 2026-11-25 | Multi-index hashing instead of a BK-tree | BK-tree; all pairs | exact results too, but vectorises in NumPy; a Python BK-tree is slow at 100k hashes | plan 3.4 |
| 2026-11-25 | Own perceptual hashes instead of `imagehash` | imagehash | avoids SciPy; about 100 lines | plan 2 |
| 2026-11-25 | `pi-heif` at run time, `pillow-heif` only in tests | pillow-heif everywhere | keeps the GPL x265 encoder out of the app | plan 2 |
| 2026-11-25 | Do not plan on `mutagen` (GPL) for phase 7; use `tinytag` and ffmpeg | mutagen | keeps an MIT-licensed bundle clean; owner may override | plan 2 |
| 2026-11-25 | Keeper scoring for all media moved before scale work (phases 8 and 9 reordered) | original order | performance work should measure the finished pipeline | plan 3 |
| 2026-11-25 | One writer connection with `synchronous=FULL` instead of a second connection for the operation log | separate FULL connection | a second writer in the same process can only deadlock against the first; scans commit in batches | 1.2a, PR 2 |
| 2026-11-25 | A carried-over user "remove" survives a new match run only if the new group still holds a file of the old group that was not marked remove; "keep" wins disagreements | carry every user decision | the user never agreed to lose a file in favour of files never shown to them | 1.2a, PR 2 |
| 2026-11-25 | Ids are never reused (AUTOINCREMENT); the operation log has no foreign key to files and refuses deletes (triggers) | plain rowids, cascades | an old id must never come to mean another file; history must survive index changes | 1.2a, PR 2 |
| 2026-11-25 | Paths stored as exact bytes; keys are NFC (and casefolded on case-insensitive roots) blobs, not unique | text paths | undecodable Linux names and lone Windows surrogates must survive | 1.2a, PR 2 |
| 2026-11-25 | Only name-surrogate reparse points (symlinks, junctions, mounts) count as links; OneDrive and dedup reparse points are files | all reparse points | otherwise whole OneDrive folders would be skipped | 1.2a, PR 2 |
| 2026-11-25 | A stored feature error is not retried until the file changes; transient errors (locks, permissions) are never stored | retry every scan | a corrupt file would be re-read on every scan | 1.2a, PR 2 |
| 2026-11-25 | SQLite 3.37+ required (STRICT tables) | no STRICT | type safety in the index; every supported Python ships a newer SQLite | 1.2a, PR 2 |
| 2026-11-25 | Own daemon-thread pool instead of `ThreadPoolExecutor` | ThreadPoolExecutor | about 4x less overhead per item, and executor threads are joined at exit, so a read stuck on a dead share would block even a second Ctrl+C | 1.2b, PR 3 |
| 2026-11-25 | On cancel, running items finish and their results are committed; `JobCancelled` is raised even if nothing was skipped | drop in-flight results | finished work is never lost, so a resumed job does only what is left; a cancelled job never looks complete | 1.2b, PR 3 |
| 2026-11-25 | Test image variants return encoded bytes plus extension; ffmpeg fixtures are bit-exact | PIL images | each variant carries its own format (WhatsApp JPEG, screenshot PNG) | 1.2c, PR 1 |
| 2026-11-25 | Pillow's own pixel limit is switched off at import; our 300 MP limit is checked on the header before decoding | keep Pillow's 179 MP limit | 200 MP phone photos are ordinary; all decoding goes through the readers | 3.1, PR 4 |
| 2026-11-25 | PNG EXIF is read only when it precedes the pixel data | let Pillow decode to find it | metadata must stay cheap and safe for any image size | 3.1, PR 4 |
| 2026-11-25 | HEIC: libheif's container rotation (`irot`/`imir`) wins over EXIF orientation | always apply EXIF | avoids rotating twice | 3.2, PR 4 |
| 2026-11-25 | RAW pixels from the embedded preview when it covers the requested size, else half-size demosaic | always demosaic | many times faster, and it is what the camera showed | 3.2, PR 4 |
| 2026-11-26 | Exact matching re-checks every group member on disk (lstat) right before grouping | trust the index | a file changed since hashing must never be offered as a duplicate | 1.3b, PR 6 |
| 2026-11-26 | Scanner settles moves, swaps and cross-volume guesses only after every root is walked; a cross-volume guess needs exactly one candidate | settle as found | results must not depend on walk order; never guess between several files | 1.3a, PR 7 |
| 2026-11-26 | A folder newly excluded by the rules marks its files missing; they come back with the same id when the rule is lifted | keep them present | the index reflects the rules; ids, features and decisions survive | 1.3a, PR 7 |
| 2026-11-26 | On Windows a rescan skips lstat when the listing shows the indexed size and time and the file has one link | lstat every file | rescans stay fast; a same-size same-time replacement is caught by the re-hash before any action | 1.3a, PR 7 |
| 2026-11-26 | Linux moves use renameat2(RENAME_NOREPLACE); without it a hard link plus a private aside folder, else refuse | plain rename | rename overwrites on Linux; the fallback never leaves a moment where another file could be removed | 2.1, PR 8 |
| 2026-11-26 | The orphan `$I` record after a Recycle Bin restore is moved into the quarantine, not deleted | delete it | MediaSift code never deletes anything inside `$Recycle.Bin` | 2.3, PR 8 |
| 2026-11-26 | An AST test lists every place in the package that may move or remove a file; anything new fails until reviewed | code review only | removal code cannot slip in unnoticed | 2.1, PR 8 |
| 2026-11-26 | Perceptual hashes resize in NumPy (exact area average), not with Pillow | Pillow resampling | Pillow versions may change resampling and silently invalidate stored hashes | 3.3, PR 14 |
| 2026-11-26 | `hashing` receives the reader lookup as an argument instead of importing `readers` | change the layer table | both are layer 2; the architecture test stays as it is | 3.3, PR 14 |
| 2026-11-29 | Reports are created exclusively; an existing path is refused (exit 4) | overwrite atomically | a mistyped path must never replace a photo; found by the no-removal test after the CLI merge | PR 11 |
| 2026-11-29 | A removed file's index row is marked missing and kept, so undo restores the same id | delete the row | features, decisions and history survive an undo | 2.5, PR 12 |
| 2026-11-29 | The JSONL manifest of a session lives in that root's quarantine session folder for every backend | database only | files can be found and restored even without the library | 2.2, PR 12 |
| 2026-11-29 | Avoided folders (WhatsApp, Downloads...) are a hard rule for exact copies only; for similar pictures they weigh, so a full-size original there is not lost | hard everywhere | quality matters more than place for near-duplicates; "backup" is on neither list | 2.4/3.6, PR 13 |
| 2026-11-29 | The keeper's reason compares it with the best file that would be removed, not with another kept file | runner-up | the reason should say why the others can go | 2.4, PR 13 |
| 2026-11-29 | Similar pairs need 2 of dHash/pHash/wHash within the threshold plus a colour check; star groups admit a member only if close to every member | plain star or union | stops chains of slightly different pictures ending in one group | 3.4, PR 14 |
| 2026-11-29 | Exact copies are left out of similar groups unless asked | include them | they belong to the exact matcher | 3.4, PR 14 |
| 2026-11-29 | Bursts are grouped by camera (or folder when unknown), consecutive gaps within the setting, and look; never removed automatically | include in similar groups | a burst is about choosing a moment, not removing copies | 3.5, PR 14 |
| 2026-11-29 | After the noon pause the lead finished tasks 2.2/2.5, 2.4/3.6 and 3.4/3.5 and wrote 2.6, 3.7 and 3.8 itself; each was still reviewed and checked on Windows and Linux before merging | wait for subagents | the subagents correctly refused to resume without the owner's codeword, which only the lead received | PR 15 |
| 2026-11-29 | Matching-quality floors live in tests/quality/floors.json: precision 0.98 (loose 0.95), recall 0.95 per variant, screenshots 0.80 | no floors | measured 1.000 for all; a drop now fails the suite | 3.8, PR 15 |
| 2026-11-30 | The window uses PySide6-Essentials as the optional `gui` extra | full PySide6 | only Widgets and Gui are needed; a smaller download; LGPL, dynamically linked | 4.0 |
| 2026-11-30 | `api.load_image(path)` is a plain function that needs no open library | a Library method | SQLite connections stay in the thread that opened them, so thumbnails can be decoded in a thread pool | 4.0 |
| 2026-11-30 | The lead wrote 4.0 (API for the window) and 4.1 (shell) itself; 4.2-4.6 go to subagents | split 4.1 too | 4.1 sets the threading, string and test patterns every later GUI task follows | 4.0/4.1 |
| 2026-11-30 | `mediasift gui` loads `mediasift.gui.app` by name with importlib | import it | the command line must work without PySide6 and stay an interface that uses only the API; a test checks that importing the CLI loads no Qt | 4.1 |
| 2026-11-30 | One worker thread owns the open library and runs work in order; callbacks run on the GUI thread; results after close, or for deleted widgets, are dropped | QThreadPool with a connection per thread | one SQLite writer, no locking in widgets; found a crash on Linux when a result reached a deleted label | 4.1 |
| 2026-11-30 | Errors in the window go to a banner that stays until closed, never a modal box (except failing to open the library) | message boxes | modal dialogs block offscreen tests and interrupt reviewing | 4.1 |
| 2026-11-30 | PRs are merged locally with `git merge --squash`, never with GitHub's merge button | GitHub squash | GitHub authored PR 16's squash with the owner's private address; it was re-authored with the noreply address and force-pushed with his approval | PR 16 |
| 2026-11-30 | The history page shows problem counts for past sessions; per-file messages only for an undo run in that window | store messages in the summary | the operation log keeps counts per session; the files themselves are listed by `mediasift history` and the manifest | 4.5, PR 19 |
| 2026-11-30 | The group list reads pages only as the view scrolls (one request in flight), drops pages from before a reload, and asks for thumbnails only for drawn rows | load every group | libraries reach 100k groups; the first page shows in well under a second | 4.2 |
| 2026-11-30 | A burst row says how many shots are chosen, not removed | same wording as duplicates | a burst is about choosing a moment; nothing in it is removed by itself | 4.2 |
