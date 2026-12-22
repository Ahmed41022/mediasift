"""The audio matcher on generated files; the pairs' logic is in ``test_audio_logic.py`` and
every format, edit and negative in ``tests/quality/test_audio_quality.py``."""

from __future__ import annotations

from pathlib import Path

import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled
from mediasift.core.types import MatchKind
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.audio_fp import STAGE_AUDIO
from mediasift.jobs.context import CancelToken, JobContext, Progress
from mediasift.match.audio import SimilarAudioMatcher
from tests.match.audio_kit import FORMATS, band, encoded, named_groups
from tests.match.library import Library
from tests.media.audio import requires_ffmpeg, silence, write_wav

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]

AUDIO = MatchKind.SIMILAR_AUDIO


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    """Contents of a song as wav, mp3 and m4a, another song, silence, and a broken file."""
    ffmpeg.configure()
    work = tmp_path_factory.mktemp("songs")
    src = write_wav(work / "song.wav", band(1, 1, 8.0))
    other = write_wav(work / "other.wav", band(2, 2, 8.0))
    names = ("mp3 32k.mp3", "aac 96k stereo.m4a")
    copies = {f"song{Path(n).suffix}": encoded(src, work / n, FORMATS[n]) for n in names}
    quiet = write_wav(work / "quiet.wav", silence(8.0))
    paths = {"song.wav": src, "other.wav": other, "quiet.wav": quiet, **copies}
    return {name: path.read_bytes() for name, path in paths.items()} | {"broken.mp3": b"x" * 999}


def put(folder: Path, made: dict[str, bytes], *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(made[name])


def test_copies_are_grouped_and_a_second_run_decodes_only_new_files(
    lib: Library, tmp_path: Path, made: dict[str, bytes]
) -> None:
    folder = tmp_path / "music"
    put(folder, made, "song.wav", "song.mp3", "other.wav", "quiet.wav", "broken.mp3")
    root = lib.add_root(folder)
    records = lib.index(root)
    first = SimilarAudioMatcher(lib.db).run(JobContext())
    assert first.unavailable_reason is None
    assert (first.fingerprints.computed, first.fingerprints.issue_count) == (4, 1)
    assert (first.files, first.silent, first.groups) == (4, 1, 1)
    assert named_groups(lib, records, AUDIO) == [{"song.wav", "song.mp3"}]

    put(folder, made, "song.m4a")
    records = lib.index(root)
    second = SimilarAudioMatcher(lib.db).run(JobContext())
    assert (second.fingerprints.computed, second.fingerprints.issue_count) == (1, 0)
    assert named_groups(lib, records, AUDIO) == [{"song.wav", "song.mp3", "song.m4a"}]


def test_cancel_while_decoding_keeps_the_previous_groups(
    lib: Library, tmp_path: Path, made: dict[str, bytes]
) -> None:
    folder = tmp_path / "music"
    put(folder, made, "song.wav", "song.mp3")
    root = lib.add_root(folder)
    lib.index(root)
    SimilarAudioMatcher(lib.db).run(JobContext())
    before = MatchesRepo(lib.db).latest_run(AUDIO)
    put(folder, made, "song.m4a", "other.wav")
    records = lib.index(root)
    token = CancelToken()

    def cancel(progress: Progress) -> None:
        if progress.stage == STAGE_AUDIO:
            token.cancel()

    with pytest.raises(JobCancelled):
        SimilarAudioMatcher(lib.db).run(JobContext(token, cancel))
    assert MatchesRepo(lib.db).latest_run(AUDIO) == before
    assert named_groups(lib, records, AUDIO) == [{"song.wav", "song.mp3"}]
