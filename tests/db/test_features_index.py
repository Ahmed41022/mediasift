"""Migration 0007: values are indexed only for the exact hashes; old libraries upgrade."""

from __future__ import annotations

from pathlib import Path

from mediasift.core.types import FileSignature, MediaType
from mediasift.db.connection import BACKUP_FOLDER, Database
from mediasift.db.features import CONTENT_FEATURES, FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.migrate import load_migrations
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo


def test_an_older_library_is_upgraded_and_keeps_its_features(tmp_path: Path) -> None:
    folder, media = tmp_path / "library", tmp_path / "media"
    media.mkdir()
    shipped = load_migrations()
    assert shipped[6].name == "features_index"
    with Database.open(folder, migrations=shipped[:6]) as old:
        root = RootsRepo(old).add(media)
        found = [
            FoundFile(root.id, f"{n}.jpg", MediaType.IMAGE, FileSignature(10, n)) for n in range(4)
        ]
        FilesRepo(old).upsert_many(found, ScansRepo(old).start())
        FeaturesRepo(old).put_many(
            FeatureValue(n + 1, name, 1, b"%d" % (n % 2), 10, n)
            for n in range(4)
            for name in ("full", "partial", "phash")
        )
    with Database.open(folder) as db:
        features = FeaturesRepo(db)
        for name in CONTENT_FEATURES:
            groups = [group.file_ids for group in features.iter_groups(name, 1, same_size=True)]
            assert groups == [(1, 3), (2, 4)]
        assert [file_id for file_id, _ in features.iter_values("phash", 1)] == [1, 2, 3, 4]
        indexes = {
            row[0]: row[1]
            for row in db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'features'"
            )
        }
        assert "features_value" not in indexes and "features_content" in indexes
        # The condition of the index names exactly the features that are grouped by value.
        for name in CONTENT_FEATURES:
            assert f"'{name}'" in indexes["features_content"]
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert len(list((folder / BACKUP_FOLDER).iterdir())) == 1


def test_groups_are_read_from_the_index_alone(db: Database) -> None:
    statements: list[str] = []
    db._conn.set_trace_callback(statements.append)
    assert list(FeaturesRepo(db).iter_groups("full", 1)) == []
    db._conn.set_trace_callback(None)
    (sql,) = [text for text in statements if "LIMIT" in text]
    plan = [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}")]
    assert any("USING COVERING INDEX features_content" in line for line in plan), plan


def test_only_the_upgrade_of_an_older_library_is_announced(tmp_path: Path) -> None:
    folder = tmp_path / "library"
    told: list[bool] = []

    def upgrading() -> None:  # before the backup, which is most of the wait
        told.append((folder / BACKUP_FOLDER).exists())

    Database.open(folder, migrations=load_migrations()[:-1], on_upgrade=upgrading).close()
    assert told == []
    Database.open(folder, on_upgrade=upgrading).close()
    assert told == [False]
    Database.open(folder, on_upgrade=upgrading).close()
    assert told == [False]
