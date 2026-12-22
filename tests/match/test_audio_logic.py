"""Finding and judging pairs of sounds (``match/sounds.py``) and the audio matcher's groups,
on fingerprints made in NumPy: no ffmpeg here."""

from __future__ import annotations

import time
from itertools import combinations
from pathlib import Path

import numpy as np
import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileRecord, MatchGroup, MatchKind
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.audio_fp import (
    AUDIO_FP_VERSION,
    FEATURE_AFP,
    HOP_SECONDS,
    SAMPLE_RATE,
    Fingerprint,
    compare,
    compare_at,
    same_sound,
)
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.jobs.context import CancelToken, JobContext, Progress
from mediasift.match import sounds
from mediasift.match.audio import SimilarAudioMatcher
from mediasift.match.sounds import (
    Agreement,
    SoundIndex,
    agreement,
    confirm,
    repeats,
    sketch,
)
from tests.match.audio_kit import (
    applause,
    band,
    fingerprint,
    joined,
    loop,
    named_groups,
    noisy_copy,
    plant,
    random_sound,
)
from tests.match.library import Library
from tests.media.audio import add_silence, noise, song, speech, tone

R = SAMPLE_RATE
AUDIO = MatchKind.SIMILAR_AUDIO


def best(a: Fingerprint, b: Fingerprint) -> Agreement | None:
    """How two fingerprints agree at the best of every shift."""
    match = compare(a, b, max_offset=None)
    return None if match is None else agreement(a, b, [round(match.offset / HOP_SECONDS)])


def same(a: Fingerprint, b: Fingerprint) -> bool:
    return confirm(best(a, b), repetitive=repeats(a) or repeats(b))


def index_of(library: list[Fingerprint]) -> SoundIndex:
    """An index over fingerprints that are already in order of their sound."""
    return SoundIndex(
        [sketch(fp) for fp in library], [int(np.count_nonzero(~fp.silent)) for fp in library]
    )


def pairs_of(library: list[Fingerprint]) -> set[tuple[int, int]]:
    index = index_of(library)
    return {(c.a, c.b) for row in range(len(index)) for c in index.candidates(row)}


# --------------------------------------------------------------------------- judging a pair


def test_compare_at_is_compare_for_known_shifts() -> None:
    tune = band(1, 1, 6.0, rate=R)
    a, b = fingerprint(tune), fingerprint(add_silence(tune, 1.0, 0.0, R))
    whole = compare(a, b, max_offset=None)
    assert whole is not None
    shift = round(whole.offset / HOP_SECONDS)
    assert compare_at(a, b, range(shift - 3, shift + 4)) == whole
    far = compare_at(a, b, [shift + 40])
    assert far is not None and far.ber > 0.35
    assert compare_at(a, b, []) is None
    assert compare_at(a, Fingerprint.empty(), [0]) is None


def test_the_average_error_hides_a_different_part_and_the_seconds_show_it() -> None:
    """Two songs with 60% in common pass the bit error rate over the whole length."""
    first, second = band(1, 1, 20.0, rate=R), band(2, 2, 20.0, rate=R)
    whole, mixed = fingerprint(first), fingerprint(joined(first, second, 0.6))
    match = compare(whole, mixed, max_offset=None)
    assert same_sound(match)  # the average alone would take them for one recording
    found = best(whole, mixed)
    assert found is not None and 0.55 < found.shared_a < 0.75 and found.worst > 0.4
    assert not confirm(found)
    # With 90% in common they are one recording with another ending.
    assert same(whole, fingerprint(joined(first, second, 0.9)))


def test_the_agreement_seen_from_the_other_side() -> None:
    tune = band(3, 3, 12.0, rate=R)
    a, b = fingerprint(tune), fingerprint(tune[: int(0.85 * tune.size)])
    found, back = best(a, b), best(b, a)
    assert found is not None and back is not None
    assert found.shared_a == pytest.approx(0.85, abs=0.03) and found.shared_b > 0.98
    turned = found.reversed()
    assert (turned.shared_a, turned.shared_b) == (back.shared_a, back.shared_b)
    assert turned.match == back.match


@pytest.mark.parametrize("seed", range(4, 8))
def test_other_recordings_of_a_tune_are_not_the_same(seed: int) -> None:
    tune = fingerprint(band(seed, seed, rate=R))
    others = {
        "another key": band(seed, seed, key=1, rate=R),
        "two keys down": band(seed, seed, key=-2, rate=R),
        "a little faster": band(seed, seed, tempo=1.03, rate=R),
        "faster": band(seed, seed, tempo=1.1, rate=R),
        "same beat, another tune": band(seed, seed + 1, rate=R),
        "same tune, another beat": band(seed + 1, seed, rate=R),
        "without the tune": band(seed, None, rate=R),
        "the first 60%": band(seed, seed, rate=R)[: int(0.6 * 12 * R)],
    }
    for name, samples in others.items():
        assert not same(tune, fingerprint(samples)), name


def test_steady_and_random_sounds_are_not_the_same() -> None:
    made = {
        "tone 440": tone(440.0, 12.0, R),
        "tone 445": tone(445.0, 12.0, R),
        "tone 600": tone(600.0, 12.0, R),
        "noise 1": noise(1, 12.0, R),
        "noise 2": noise(2, 12.0, R),
        "applause 1": applause(1, rate=R),
        "applause 2": applause(2, rate=R),
        "song": song(1, 12.0, R),
    }
    prints = {name: fingerprint(samples) for name, samples in made.items()}
    for (x, a), (y, b) in combinations(prints.items(), 2):
        assert not same(a, b), (x, y)


def test_repetitive_sounds_must_agree_closely() -> None:
    """Loops of one rhythm share the attacks of their notes, which is most of their bits."""
    loops = {
        "one note": loop((440.0,) * 4, 12, rate=R),
        "one note of four": loop((440.0, 440.0, 523.0, 440.0), 12, rate=R),
        "three notes": loop((440.0, 523.0, 440.0, 659.0), 12, rate=R),
        "another note": loop((523.0,) * 4, 12, rate=R),
    }
    prints = {name: fingerprint(samples) for name, samples in loops.items()}
    assert all(repeats(fp) for fp in prints.values())
    passed = 0
    for (x, a), (y, b) in combinations(prints.items(), 2):
        passed += confirm(best(a, b))  # what music that does not repeat has to pass
        assert not same(a, b), (x, y)
    assert passed > 0
    # A copy at a high bit rate, turned down and with silence in front, is still found.
    quieter = add_silence(0.5 * loops["three notes"], 0.5, 0.0, R)
    assert same(prints["three notes"], fingerprint(quieter))


def test_music_and_speech_do_not_count_as_repetitive() -> None:
    sounds_made = [band(seed, seed, rate=R) for seed in range(4)]
    sounds_made += [speech(list(range(seed, seed + 12)), rate=R) for seed in range(4)]
    assert not any(repeats(fingerprint(samples)) for samples in sounds_made)
    assert not repeats(fingerprint(song(1, 1.0, R)))  # too short to say


def test_one_other_word_in_a_short_announcement_is_another_announcement() -> None:
    words = [11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
    first = fingerprint(speech(words, rate=R))
    other = fingerprint(speech([*words[:5], 99, *words[6:]], rate=R))
    assert first.sound_seconds < sounds.SHORT_SECONDS
    assert not same(first, other)


# --------------------------------------------------------------------------- the index


def test_the_index_names_copies_and_where_they_line_up() -> None:
    rng = np.random.default_rng(5)
    original = random_sound(rng, 5000)
    copy = noisy_copy(rng, original, 0.2, start=300, end=200)
    others = [random_sound(rng, 4900 + n) for n in range(40)]
    library = sorted([original, copy, *others], key=len)
    index = index_of(library)
    a, b = library.index(copy), library.index(original)
    found = index.candidates(a)
    assert [candidate.b for candidate in found] == [b]
    assert min(abs(shift - 300) for shift in found[0].shifts) <= 1
    assert index.candidates(b) == []  # each pair once, from the shorter


def test_only_sounds_of_nearly_one_length_are_looked_up() -> None:
    rng = np.random.default_rng(6)
    whole = random_sound(rng, 3000)
    cuts = [Fingerprint(whole.values[:count], whole.silent[:count]) for count in (2300, 2500)]
    assert pairs_of([*cuts, whole]) == {(0, 1), (1, 2)}


def test_sounds_must_be_in_order_of_length() -> None:
    rng = np.random.default_rng(7)
    with pytest.raises(ValueError, match="order"):
        index_of([random_sound(rng, 100), random_sound(rng, 90)])
    assert len(index_of([])) == 0


def test_a_common_pattern_does_not_flood_the_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Different recordings with one long jingle: its keys are in all of them."""
    rng = np.random.default_rng(8)
    jingle = random_sound(rng, 300)
    library = []
    for _ in range(60):
        rest = random_sound(rng, 700)
        values = np.concatenate([jingle.values, rest.values])
        library.append(Fingerprint(values, np.zeros(1000, np.bool_)))
    assert len(pairs_of(library)) > 1500  # while they are few, all are candidates
    monkeypatch.setattr(sounds, "COMMON_FILES", 20)
    assert len(pairs_of(library)) < 100


def test_a_library_is_indexed_and_looked_up_quickly() -> None:
    rng = np.random.default_rng(9)
    library = [random_sound(rng, 2000 + 3 * n) for n in range(150)]
    copies = [noisy_copy(rng, library[n], 0.15, end=30) for n in range(0, 150, 10)]
    everything = sorted([*library, *copies], key=len)
    started = time.perf_counter()
    found = pairs_of(everything)
    assert time.perf_counter() - started < 5.0
    assert len(found) == len(copies)  # every copy, and no unrelated pair


# --------------------------------------------------------------------------- the matcher


def run(lib: Library, job: JobContext | None = None, **options: bool) -> list[MatchGroup]:
    SimilarAudioMatcher(lib.db, **options).run(job or JobContext())
    return list(MatchesRepo(lib.db).iter_groups(AUDIO))


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "music"


def store_full_hash(lib: Library, record: FileRecord, value: bytes) -> None:
    signature = record.signature
    FeaturesRepo(lib.db).put_many(
        [
            FeatureValue(
                record.id, FEATURE_FULL, FULL_VERSION, value, signature.size, signature.mtime_ns
            )
        ]
    )


def test_groups_and_their_evidence(lib: Library, folder: Path) -> None:
    rng = np.random.default_rng(10)
    tune, other = random_sound(rng, 1000), random_sound(rng, 1000)
    records = plant(
        lib,
        lib.add_root(folder),
        {
            "tune.mp3": tune,
            "tune.flac": noisy_copy(rng, tune, 0.02),
            "trimmed.m4a": noisy_copy(rng, tune, 0.1, start=120),
            "other.mp3": other,
            "silent.wav": Fingerprint.empty(),
            "short.wav": random_sound(rng, 30),
        },
    )
    result = SimilarAudioMatcher(lib.db).run(JobContext())
    assert (result.groups, result.files, result.silent, result.short) == (1, 6, 1, 1)
    assert result.confirmed == 3 and result.fingerprints.computed == 0
    (group,) = MatchesRepo(lib.db).iter_groups(AUDIO)
    names = {record.id: rel for rel, record in records.items()}
    centre = next(m for m in group.members if m.evidence.get("centre"))
    assert centre.evidence == {"centre": True} and centre.distance == 0.0
    members = {names[m.file_id]: m for m in group.members}
    assert set(members) == {"tune.mp3", "tune.flac", "trimmed.m4a"}
    trimmed = members["trimmed.m4a"].evidence
    assert trimmed["offset"] == pytest.approx(-120 * HOP_SECONDS, abs=0.001)
    assert trimmed["coverage"] == 1.0
    assert trimmed["centre_coverage"] == pytest.approx(0.88, abs=0.001)
    assert trimmed["compared"] == pytest.approx(880 * HOP_SECONDS, abs=0.001)
    assert members["trimmed.m4a"].distance == trimmed["ber"] == pytest.approx(0.12, abs=0.03)
    assert group.confidence == pytest.approx(1 - trimmed["ber"], abs=0.001)
    sizes = [records[name].signature.size for name in members]
    assert group.reclaimable_bytes == sum(sizes) - max(sizes) == result.reclaimable_bytes


def test_copies_trimmed_at_opposite_ends_share_a_group(lib: Library, folder: Path) -> None:
    """Each holds 82% of the whole, but only 78% of each other."""
    rng = np.random.default_rng(11)
    tune = random_sound(rng, 1000)
    late, early = noisy_copy(rng, tune, 0.05, start=180), noisy_copy(rng, tune, 0.05, end=180)
    assert not same(late, early)
    records = plant(
        lib, lib.add_root(folder), {"whole.flac": tune, "late.mp3": late, "early.mp3": early}
    )
    run(lib)
    assert named_groups(lib, records, AUDIO) == [{"whole.flac", "late.mp3", "early.mp3"}]


def test_two_tunes_over_one_backing_do_not_meet_through_it(lib: Library, folder: Path) -> None:
    """Both are close to the version in between and far from each other: never one group."""
    rng = np.random.default_rng(12)
    middle = random_sound(rng, 1000)
    first, second = noisy_copy(rng, middle, 0.2), noisy_copy(rng, middle, 0.2)
    assert same(first, middle) and same(second, middle) and not same(first, second)
    records = plant(
        lib, lib.add_root(folder), {"middle.mp3": middle, "a.mp3": first, "b.mp3": second}
    )
    run(lib)
    (group,) = named_groups(lib, records, AUDIO)
    assert "middle.mp3" in group and len(group) == 2


def test_equal_fingerprints_group_and_identical_files_are_left_to_the_exact_matcher(
    lib: Library, folder: Path
) -> None:
    rng = np.random.default_rng(13)
    tune, retagged, lone = (random_sound(rng, 500 + n) for n in range(3))
    records = plant(
        lib,
        lib.add_root(folder),
        {
            "tune.mp3": tune,
            "tune copy.mp3": tune,
            "tune.ogg": noisy_copy(rng, tune, 0.05),
            "tagged.mp3": retagged,
            "tagged otherwise.mp3": retagged,
            "lone.mp3": lone,
            "lone copy.mp3": lone,
        },
    )
    for name in ("tune.mp3", "tune copy.mp3"):
        store_full_hash(lib, records[name], b"t" * 32)
    for name in ("lone.mp3", "lone copy.mp3"):
        store_full_hash(lib, records[name], b"l" * 32)
    store_full_hash(lib, records["tagged.mp3"], b"1" * 32)
    store_full_hash(lib, records["tagged otherwise.mp3"], b"2" * 32)

    # The copies meet through the ogg file; the lone pair of identical files is not a group.
    tunes = {"tune.mp3", "tune copy.mp3", "tune.ogg"}
    tagged = {"tagged.mp3", "tagged otherwise.mp3"}
    groups = run(lib)
    assert sorted(map(sorted, named_groups(lib, records, AUDIO))) == [
        sorted(tagged),
        sorted(tunes),
    ]
    by_size = {len(group.members): group for group in groups}
    member = next(m for m in by_size[2].members if not m.evidence.get("centre"))
    assert member.distance == 0.0 and member.evidence["coverage"] == 1.0
    assert by_size[2].confidence == 1.0

    run(lib, include_exact=True)
    assert {"lone.mp3", "lone copy.mp3"} in named_groups(lib, records, AUDIO)


def test_a_changed_file_is_not_grouped_by_its_old_sound(lib: Library, folder: Path) -> None:
    rng = np.random.default_rng(14)
    tune = random_sound(rng, 500)
    root = lib.add_root(folder)
    plant(lib, root, {"a.mp3": tune, "b.mp3": noisy_copy(rng, tune, 0.05)})
    assert len(run(lib)) == 1
    (folder / "b.mp3").write_bytes(b"not a sound any more")
    lib.refresh(root, ["b.mp3"])
    assert run(lib) == []


def test_cancel_while_comparing_keeps_the_previous_groups(lib: Library, folder: Path) -> None:
    rng = np.random.default_rng(15)
    tune = random_sound(rng, 500)
    root = lib.add_root(folder)
    records = plant(lib, root, {"a.mp3": tune, "b.mp3": noisy_copy(rng, tune, 0.05)})
    run(lib)
    before = MatchesRepo(lib.db).latest_run(AUDIO)
    records = plant(lib, root, {"c.mp3": noisy_copy(rng, tune, 0.05)}) | records

    token = CancelToken()
    seen: list[str] = []

    def cancel(progress: Progress) -> None:
        seen.append(progress.stage)
        if progress.stage == sounds.STAGE_COMPARE:
            token.cancel()

    with pytest.raises(JobCancelled):
        run(lib, JobContext(token, cancel))
    assert sounds.STAGE_INDEX in seen
    assert MatchesRepo(lib.db).latest_run(AUDIO) == before
    assert named_groups(lib, records, AUDIO) == [{"a.mp3", "b.mp3"}]
    run(lib)
    assert named_groups(lib, records, AUDIO) == [{"a.mp3", "b.mp3", "c.mp3"}]


def test_without_ffmpeg_known_sounds_are_still_grouped(
    lib: Library, folder: Path, tmp_path: Path
) -> None:
    rng = np.random.default_rng(16)
    tune = random_sound(rng, 500)
    root = lib.add_root(folder)
    plant(lib, root, {"a.mp3": tune, "b.mp3": noisy_copy(rng, tune, 0.05)})
    (folder / "new.mp3").write_bytes(b"never read")
    lib.index(root)
    nowhere = tmp_path / "nowhere"
    ffmpeg.configure(str(nowhere / "ffmpeg"), str(nowhere / "ffprobe"))
    try:
        result = SimilarAudioMatcher(lib.db).run(JobContext())
    finally:
        ffmpeg.configure()
    assert result.groups == 1 and result.fingerprints.unavailable == 1
    assert result.unavailable_reason
    assert FeaturesRepo(lib.db).errors(FEATURE_AFP, AUDIO_FP_VERSION) == []


def test_fingerprints_are_read_again_when_the_cache_is_small(
    lib: Library, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Memory is bounded: with room for two fingerprints the result is the same."""
    rng = np.random.default_rng(17)
    tune = random_sound(rng, 500)
    copies = {f"{n}.mp3": noisy_copy(rng, tune, 0.05) for n in range(6)}
    records = plant(lib, lib.add_root(folder), copies)
    monkeypatch.setattr(sounds, "CACHE_BYTES", 1)
    finder = sounds.SoundFinder(lib.db)
    assert len(finder.find(JobContext()).pairs) == 15
    assert len(finder._cache) == 2
    run(lib)
    assert named_groups(lib, records, AUDIO) == [set(copies)]
