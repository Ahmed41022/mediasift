"""Precision and recall of copies of one recording, and of voice notes, on a generated set.

Every original gets every copy of ``tests/match/audio_kit.py``. The negatives are made from the
originals, so that they share notes, drums or whole minutes with them, or are the sounds that
make common fingerprints: tones, loops, noise, applause and silence. Recall: the share of
copies in their original's group. Precision: the share of pairs inside groups that belong
together. ``candidates``: the share of copies the index names, before any is confirmed, so a
drop in recall can be told from a drop in the index. The voice notes are in the same library:
near-exact copies under their own names, and what the same people said in nearly the same
words. The floors are in floors_audio.json; a
drop below one fails here and needs a logged decision.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator, Mapping
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from mediasift.core import ffmpeg
from mediasift.core.types import FileRecord, MatchKind
from mediasift.db.connection import Database
from mediasift.hashing.audio_fp import (
    HOP_SECONDS,
    MIN_COVERAGE,
    Fingerprint,
    compare,
    load_fingerprints,
)
from mediasift.jobs.context import JobContext
from mediasift.match.audio import SimilarAudioMatcher
from mediasift.match.sounds import COPY_BER, Agreement, SoundIndex, agreement, sketch
from mediasift.match.voice import VoiceNoteMatcher, near_exact
from tests.match.audio_kit import (
    ALL_COPIES,
    AMR_COPY,
    FIVE_FORMATS,
    SECONDS,
    VOICE_COPIES,
    VOICE_NOTE,
    Samples,
    applause,
    band,
    copies,
    encoded,
    five_formats,
    has_encoder,
    joined,
    loop,
    named_groups,
)
from tests.match.library import Library, rel_of
from tests.media.audio import (
    melody,
    noise,
    requires_ffmpeg,
    sentence,
    silence,
    song,
    speech,
    tone,
    write_wav,
)

pytestmark = [pytest.mark.ffmpeg, pytest.mark.slow, requires_ffmpeg]

FLOORS = json.loads((Path(__file__).with_name("floors_audio.json")).read_text(encoding="utf-8"))
BANDS = range(301, 305)


def originals() -> dict[str, Samples]:
    made = {f"band{seed}": band(seed, seed) for seed in BANDS}
    return made | {"melody311": melody(311, SECONDS), "song321": song(321, SECONDS)}


def negatives() -> dict[str, Samples]:
    """Sounds that belong to nothing else, by name; those of a band by its name first."""
    made: dict[str, Samples] = {}
    for seed in BANDS[:3]:
        tune = band(seed, seed)
        made |= {
            f"band{seed} semitone up": band(seed, seed, key=1),
            f"band{seed} faster": band(seed, seed, tempo=1.04),
            f"band{seed} other tune": band(seed, seed + 50),
            f"band{seed} other beat": band(seed + 50, seed),
            f"band{seed} excerpt": tune[: int(0.6 * tune.size)],
            f"band{seed} shared intro": joined(tune, band(seed + 90, seed + 90), 0.5),
        }
    made |= {
        "tone 440": tone(440.0, SECONDS),
        "tone 660": tone(660.0, SECONDS),
        "one note": loop((440.0,) * 4, 12),
        "loop": loop((440.0, 523.0, 440.0, 659.0), 12),
        "other loop": loop((440.0, 587.0, 523.0, 440.0), 12),
        "noise 1": noise(1, SECONDS),
        "noise 2": noise(2, SECONDS),
        "applause 1": applause(1),
        "applause 2": applause(2),
        "silence": silence(SECONDS),
        "almost silent": noise(3, SECONDS) * 0.0005,
    }
    return made


def voice_notes() -> dict[str, Samples]:
    """Voice notes by file name: two sentences of each of three speakers."""
    return {
        f"PTT-2024010{speaker}-WA000{number}.opus": speech(
            sentence(10 * speaker + number, 12), speaker=speaker
        )
        for speaker in (1, 2, 3)
        for number in (1, 2)
    }


def other_notes() -> dict[str, Samples]:
    """What the same speakers said that is no copy, by file name."""
    made: dict[str, Samples] = {}
    for speaker in (1, 2, 3):
        for number in (1, 2):
            words = sentence(10 * speaker + number, 12)
            name = f"PTT-2024020{speaker}-WA00{number}"
            made |= {
                f"{name}1.opus": speech([*words[:5], 1, 2, *words[7:]], speaker=speaker),
                f"{name}2.opus": speech(words, speaker=speaker, take=1),
                f"{name}3.opus": speech(words, speaker=speaker + 4),
            }
    return made


@dataclass
class Labelled:
    """The indexed set: records by relative path, and the label of every file."""

    lib: Library
    records: dict[str, FileRecord]
    labels: dict[str, str]

    def fingerprints(self) -> dict[str, Fingerprint]:
        found = load_fingerprints(self.lib.db, [record.id for record in self.records.values()])
        return {rel: found[record.id] for rel, record in self.records.items()}


def _generate_voice(
    pool: Executor, folder: Path, work: Path, waiting: dict[Future[Path], str]
) -> None:
    """The voice notes in ``folder``, and beside each a folder of the copies made from it."""
    copied = VOICE_COPIES | (AMR_COPY if has_encoder("libopencore_amrnb") else {})
    notes = {}
    for name, samples in {**voice_notes(), **other_notes()}.items():
        src = write_wav(work / f"{name}.wav", samples)
        notes[name] = pool.submit(encoded, src, folder / name, VOICE_NOTE)
        waiting[notes[name]] = name
    for name in voice_notes():
        src = notes[name].result()
        for copy, args in copied.items():
            waiting[pool.submit(encoded, src, folder / src.stem / copy, args)] = name


def _generate(folder: Path, work: Path) -> dict[str, str]:
    labels: dict[str, str] = {}
    with ThreadPoolExecutor(8) as pool:
        waiting: dict[Future[Path], str] = {}
        for name, samples in originals().items():
            waiting |= dict.fromkeys(copies(pool, folder, work, name, samples).values(), name)
            labels[f"{name}/original.wav"] = name
        for name, samples in negatives().items():
            write_wav(folder / "n" / f"{name}.wav", samples)
            labels[f"n/{name}.wav"] = name
        for future in five_formats(pool, folder / "five", work, melody(99, SECONDS)):
            waiting[future] = "five"
        _generate_voice(pool, folder / "voice", work, waiting)
        labels |= {rel_of(future.result(), folder): name for future, name in waiting.items()}
    return labels


@pytest.fixture(scope="module")
def labelled(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Labelled]:
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("audio-quality")
    labels = _generate(base / "music", base / "work")
    db = Database.open(base / "library")
    lib = Library(db)
    records = lib.index(lib.add_root(base / "music"))
    assert set(records) == set(labels)
    SimilarAudioMatcher(db).run(JobContext())
    VoiceNoteMatcher(db).run(JobContext())
    yield Labelled(lib, records, labels)
    db.close()


def _candidates(prints: Mapping[str, Fingerprint]) -> set[frozenset[str]]:
    sizes = {name: int(np.count_nonzero(~fp.silent)) for name, fp in prints.items()}
    order = sorted((name for name in prints if sizes[name]), key=lambda name: sizes[name])
    index = SoundIndex([sketch(prints[name]) for name in order], [sizes[name] for name in order])
    return {
        frozenset((order[found.a], order[found.b]))
        for row in range(len(index))
        for found in index.candidates(row)
    }


def test_one_melody_in_five_formats_is_one_group_and_unrelated_melodies_are_none(
    labelled: Labelled,
) -> None:
    """What the phase is done by (docs/PLAN.md, phase 7)."""
    groups = named_groups(labelled.lib, labelled.records, MatchKind.SIMILAR_AUDIO)
    five = {f"five/{name}" for name in FIVE_FORMATS}
    assert [group for group in groups if group & five] == [five]
    alone = {rel for rel in labelled.records if rel.startswith("n/")}
    assert len(alone) == len(negatives())
    assert not set().union(*groups) & alone


def test_quality_does_not_drop(labelled: Labelled) -> None:
    groups = named_groups(labelled.lib, labelled.records, MatchKind.SIMILAR_AUDIO)
    group_of = {rel: number for number, group in enumerate(groups) for rel in group}
    pairs = [pair for group in groups for pair in itertools.combinations(sorted(group), 2)]
    right = sum(1 for a, b in pairs if labelled.labels[a] == labelled.labels[b])
    names = list(originals())
    candidates = _candidates(labelled.fingerprints())
    numbers = {"precision": right / len(pairs)}
    for copy in ALL_COPIES:
        made = [(f"{name}/original.wav", f"{name}/{copy}") for name in names]
        together = sum(a in group_of and group_of.get(b) == group_of[a] for a, b in made)
        numbers[f"recall:{copy}"] = together / len(made)
        numbers[f"candidates:{copy}"] = sum(frozenset(p) in candidates for p in made) / len(made)
    print("\n" + "\n".join(f"{key} = {value:.3f}" for key, value in numbers.items()))
    floors = FLOORS["similar_audio"]
    assert numbers["precision"] >= floors["precision"], numbers
    for key, value in numbers.items():
        kind = {"recall": "recall", "candidates": "candidate_recall"}.get(key.split(":")[0])
        assert kind is None or value >= floors[kind], (key, value, numbers)


def test_voice_note_quality_does_not_drop(labelled: Labelled) -> None:
    groups = named_groups(labelled.lib, labelled.records, MatchKind.VOICE_NOTE)
    group_of = {rel: number for number, group in enumerate(groups) for rel in group}
    pairs = [pair for group in groups for pair in itertools.combinations(sorted(group), 2)]
    right = sum(1 for a, b in pairs if labelled.labels[a] == labelled.labels[b])
    numbers = {"precision": right / len(pairs)}
    names = list(voice_notes())
    made = {rel for rel in labelled.records if rel.startswith("voice/") and rel.count("/") == 2}
    for copy in sorted({Path(rel).name for rel in made}):
        found = [
            f"voice/{name}" in group_of
            and group_of.get(f"voice/{Path(name).stem}/{copy}") == group_of[f"voice/{name}"]
            for name in names
        ]
        numbers[f"recall:{copy}"] = sum(found) / len(found)
    print("\n" + "\n".join(f"voice {key} = {value:.3f}" for key, value in numbers.items()))
    floors = FLOORS["voice_note"]
    assert numbers["precision"] >= floors["precision"], groups
    assert all(v >= floors["recall"] for k, v in numbers.items() if k != "precision"), numbers

    # The two kinds never share a file, and music is never a voice note.
    music = named_groups(labelled.lib, labelled.records, MatchKind.SIMILAR_AUDIO)
    assert not set(group_of) & set().union(*music)
    assert all(rel.startswith("voice/") for rel in group_of)


def test_the_closest_voice_notes(labelled: Labelled) -> None:
    """How far copies and other notes are from the limits, printed for the record."""
    prints = labelled.fingerprints()
    copied, others = [], []
    for name in voice_notes():
        for rel in labelled.records:
            if rel.startswith("voice/") and rel != f"voice/{name}":
                found = _best(prints[f"voice/{name}"], prints[rel])
                if found is not None:
                    copy = labelled.labels[rel] == name
                    (copied if copy else others).append((found.worst, found.match.ber, rel))
                    assert near_exact(found) == copy, (name, rel, found)
    print("\nworst copies:", *sorted(copied, reverse=True)[:4], sep="\n  ")
    print("closest other notes:", *sorted(others)[:4], sep="\n  ")
    print("lowest bit error rate:", *sorted(others, key=lambda e: e[1])[:4], sep="\n  ")


def test_the_closest_negatives_and_the_worst_copies(labelled: Labelled) -> None:
    """How far both are from the limits, printed for the record. No negative that shares
    enough of the recording it was made from agrees with it as well as the worst copy."""
    prints = labelled.fingerprints()
    copied: list[tuple[float, float, str]] = []
    others: list[tuple[float, float, str]] = []
    for name in originals():
        original = prints[f"{name}/original.wav"]
        for rel in labelled.records:
            if rel.startswith((f"{name}/", f"n/{name} ")) and not rel.endswith("original.wav"):
                found = _best(original, prints[rel])
                assert found is not None
                shared = min(found.shared_a, found.shared_b)
                (others if rel.startswith("n/") else copied).append((found.rate, shared, rel))
    copied.sort(reverse=True)
    close = sorted(entry for entry in others if entry[1] >= 0.7)
    most = sorted((entry for entry in others if entry[0] <= COPY_BER), key=lambda e: -e[1])
    for title, entries in (
        ("worst copies", copied),
        ("negatives sharing 0.7 or more, the closest first", close),
        ("negatives within the bit error rate, sharing most first", most),
    ):
        print(f"\n{title}:")
        print(*(f"  ber {b:.3f} shared {c:.2f} {rel}" for b, c, rel in entries[:5]), sep="\n")
    assert (
        copied[0][0]
        < COPY_BER
        < min((ber for ber, shared, _ in others if shared >= 0.8), default=1.0)
    )
    assert most[0][1] < MIN_COVERAGE - 0.1 and min(c for _, c, _ in copied) > MIN_COVERAGE


def _best(a: Fingerprint, b: Fingerprint) -> Agreement | None:
    match = compare(a, b, max_offset=None)
    return None if match is None else agreement(a, b, [round(match.offset / HOP_SECONDS)])
