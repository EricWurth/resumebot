"""Tests for backup_local.py and lib/backupfile.py (the one implementation of a backup): stdlib unittest, run by CI
(python -m unittest discover -s scripts). Temporary folders and an injected clock only."""

import gzip
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import backup_local as b  # noqa: E402
import backupfile as f  # noqa: E402
import restore_local as r  # noqa: E402

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)


def make_sqlite_data_dir(root: Path, rows: int = 5, extra_env: str = "") -> tuple[Path, Path]:
    """A data folder whose .env names a WAL-mode SQLite file; returns (data folder, database file)."""
    data = root / "data"
    data.mkdir()
    db = data / "app.db"
    (data / ".env").write_text(f"JOBSEARCH_DATABASE_URL=sqlite+aiosqlite:///{db.as_posix()}\n{extra_env}", encoding="utf-8")
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY, note TEXT)")
    conn.execute("CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))")
    conn.execute("CREATE TABLE profile_versions (kind TEXT, version INTEGER, data TEXT, saved_at TEXT)")
    conn.executemany("INSERT INTO parent (id, note) VALUES (?, ?)", [(i, f"row {i} " * 20) for i in range(rows)])
    conn.commit()
    conn.close()
    return data, db


def save_settings(db: Path, version: int, **values) -> None:
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO profile_versions (kind, version, data, saved_at) VALUES ('settings', ?, ?, ?)",
                 (version, json.dumps(values), f"2026-11-{version:02d} 00:00:00"))
    conn.commit()
    conn.close()


def dump_of(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


class BackupMaking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log: list[str] = []

    def test_a_sqlite_url_is_backed_up_compressed_without_pg_dump_even_while_a_writer_holds_the_database_open(self):
        data, db = make_sqlite_data_dir(self.root)
        writer = sqlite3.connect(db)
        self.addCleanup(writer.close)
        writer.execute("INSERT INTO parent (id, note) VALUES (100, 'late')")
        writer.commit()  # lives in the -wal file only: a plain file copy would miss it
        with mock.patch.object(b.base, "find_pg_tool", side_effect=AssertionError("pg_dump must not be looked for")):
            self.assertEqual(b.backup_once(data, None, self.log.append, NOW), 0)
        made = f.listed(data / "backups", f.COMPRESSED_NAME)
        self.assertEqual([p.name for p in made], ["resumebot-20261122-080000Z-update.sqlite3.gz"])  # the update's mark
        self.assertEqual([p.name for p in (data / "backups").iterdir()], [made[0].name])  # no .part, -wal or -shm left
        with gzip.open(made[0]) as reading:
            self.assertTrue(reading.read(16).startswith(b"SQLite format 3"))

    def test_a_compressed_backup_is_smaller_than_the_database(self):
        data, db = make_sqlite_data_dir(self.root, rows=400)
        made = f.make(db, data / "backups", 7, NOW, self.log.append)
        self.assertLess(made.stat().st_size, db.stat().st_size)

    def test_a_compressed_backup_restores_to_an_identical_database(self):
        data, db = make_sqlite_data_dir(self.root, rows=40)
        before = dump_of(db)
        made = f.make(db, data / "backups", 7, NOW, self.log.append)
        conn = sqlite3.connect(db)
        conn.execute("DELETE FROM parent")
        conn.commit()
        conn.close()
        r.restore_once(data, made, self.log.append, lambda _url: False)
        self.assertEqual(dump_of(db), before)

    def test_an_older_plain_backup_still_restores(self):
        data, db = make_sqlite_data_dir(self.root, rows=9)
        before = dump_of(db)
        plain = data / "resumebot-20261101-120000.sqlite3"
        f.copy_sqlite(db, plain)
        conn = sqlite3.connect(db)
        conn.execute("DELETE FROM parent")
        conn.commit()
        conn.close()
        r.restore_once(data, plain, self.log.append, lambda _url: False)
        self.assertEqual(dump_of(db), before)

    def test_a_damaged_compressed_backup_changes_nothing_when_restored(self):
        data, db = make_sqlite_data_dir(self.root)
        bad = data / "resumebot-20261101-120000Z.sqlite3.gz"
        bad.write_bytes(b"this is not gzip" * 20)
        before = dump_of(db)
        with self.assertRaises(f.base.Stop):
            r.restore_once(data, bad, self.log.append, lambda _url: False)
        self.assertEqual(dump_of(db), before)
        self.assertEqual([p.name for p in data.iterdir() if ".before-restore-" in p.name], [])

    def test_a_copy_that_fails_the_integrity_check_keeps_nothing_and_deletes_nothing(self):
        data, db = make_sqlite_data_dir(self.root)
        backups = data / "backups"
        backups.mkdir()
        old = backups / "resumebot-20260101-000000Z.sqlite3.gz"
        old.write_bytes(b"old")
        with mock.patch.object(f.base, "check_sqlite_file", return_value="quick_check: broken"):
            with self.assertRaises(f.base.Stop):
                f.make(db, backups, 7, NOW, self.log.append)
        self.assertEqual([p.name for p in backups.iterdir()], [old.name])  # the very old one stays: nothing was deleted

    def test_a_copy_with_a_row_pointing_at_a_missing_parent_is_not_kept(self):
        data, db = make_sqlite_data_dir(self.root)
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO child (id, parent_id) VALUES (1, 999)")  # foreign keys are off on this connection
        conn.commit()
        conn.close()
        with self.assertRaises(f.base.Stop) as raised:
            b.backup_once(data, None, self.log.append, NOW)
        self.assertIn("foreign_key_check", str(raised.exception))
        self.assertEqual(list((data / "backups").iterdir()), [])

    def test_an_unexpected_failure_exits_with_two_or_more_never_one(self):
        data, _ = make_sqlite_data_dir(self.root)
        with mock.patch.object(b.backups_lib, "make", side_effect=PermissionError("locked file")):
            status = b.main(["--data-dir", str(data)])
        self.assertGreaterEqual(status, 2)  # the release stops only on 2 or more; Python's own exit 1 would go on

    def test_a_write_that_fails_with_an_os_error_exits_with_two_or_more_and_deletes_nothing(self):
        data, _ = make_sqlite_data_dir(self.root)
        backups = data / "backups"
        backups.mkdir()
        older = backups / f.stamp_name("sqlite3.gz", NOW - timedelta(days=2), marked=True)
        older.write_bytes(b"x")
        with mock.patch.object(f, "write", side_effect=OSError("disk full")):
            status = b.main(["--data-dir", str(data)])
        self.assertGreaterEqual(status, 2)
        self.assertEqual([p.name for p in backups.iterdir()], [older.name])

    def test_an_update_backup_that_fails_its_check_leaves_the_older_update_backup_and_every_nightly_one(self):
        data, _ = make_sqlite_data_dir(self.root)
        backups = data / "backups"
        backups.mkdir()
        older = backups / f.stamp_name("sqlite3.gz", NOW - timedelta(days=2), marked=True)
        nightly = backups / f.stamp_name("sqlite3.gz", NOW - timedelta(days=1))
        older.write_bytes(b"x")
        nightly.write_bytes(b"x")
        with mock.patch.object(f.base, "check_sqlite_file", return_value="quick_check: broken"):
            with self.assertRaises(f.base.Stop):
                b.backup_once(data, None, self.log.append, NOW)
        self.assertEqual(sorted(p.name for p in backups.iterdir()), sorted([older.name, nightly.name]))  # no .part left

    def test_the_update_backup_is_made_with_back_up_every_night_switched_off(self):
        data, db = make_sqlite_data_dir(self.root)
        save_settings(db, 1, backup_nightly=False)
        self.assertEqual(b.backup_once(data, None, self.log.append, NOW), 0)
        made = f.listed(data / "backups")
        self.assertEqual(len(made), 1)
        self.assertTrue(f.is_marked(made[0].name))

    def test_a_copy_that_fails_its_check_exits_with_status_two(self):
        data, _ = make_sqlite_data_dir(self.root)
        with mock.patch.object(f.base, "check_sqlite_file", return_value="quick_check: broken"):
            self.assertEqual(b.main(["--data-dir", str(data)]), 2)
        self.assertEqual(list((data / "backups").iterdir()), [])

    def test_a_missing_database_file_stops_with_exit_status_two(self):
        data, _ = make_sqlite_data_dir(self.root)
        for leftover in data.glob("app.db*"):
            leftover.unlink()
        self.assertEqual(b.main(["--data-dir", str(data)]), 2)

    def test_nothing_is_sent_off_the_computer_and_no_second_place_is_read(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        data, _ = make_sqlite_data_dir(self.root, extra_env=f"RESUMEBOT_BACKUP_DIR={elsewhere.as_posix()}\n")
        self.assertEqual(b.backup_once(data, None, self.log.append, NOW), 0)
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertFalse(any(word in line for line in self.log for word in ("second", "RESUMEBOT_BACKUP_DIR")))
        for name in ("second_place", "copy_to", "BACKUP_KEY", "KEEP"):
            self.assertFalse(hasattr(b, name), name)


class DaysKept(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_the_default_is_seven_days_when_none_is_saved(self):
        _, db = make_sqlite_data_dir(self.root)
        self.assertEqual(f.DEFAULT_DAYS, 7)
        self.assertEqual(f.days_kept(db), 7)

    def test_the_newest_saved_version_is_read(self):
        _, db = make_sqlite_data_dir(self.root)
        save_settings(db, 1, backup_days_kept=3)
        save_settings(db, 2, backup_days_kept=30)
        self.assertEqual(f.days_kept(db), 30)

    def test_a_bad_value_or_a_missing_table_or_file_reads_as_the_default(self):
        _, db = make_sqlite_data_dir(self.root)
        for n, bad in enumerate((0, -2, "many", None, True, 2.5), start=1):
            save_settings(db, n, backup_days_kept=bad)
            self.assertEqual(f.days_kept(db), 7, bad)
        conn = sqlite3.connect(db)
        conn.execute("DROP TABLE profile_versions")
        conn.close()
        self.assertEqual(f.days_kept(db), 7)
        self.assertEqual(f.days_kept(self.root / "nope.db"), 7)

    def test_an_update_backup_keeps_only_the_newest_update_backup_and_leaves_every_nightly_one(self):
        # old behaviour: the update's backup pruned every backup older than the days kept; new: it replaces only the
        # older update backup (docs/spec/backlog/database-plan.md, W8)
        data, db = make_sqlite_data_dir(self.root)
        backups = data / "backups"
        backups.mkdir()
        for days_ago in (1, 10):
            (backups / f.stamp_name("sqlite3.gz", NOW - timedelta(days=days_ago))).write_bytes(b"x")  # nightly, one past 7 days
        (backups / f.stamp_name("sqlite3.gz", NOW - timedelta(days=3), marked=True)).write_bytes(b"x")
        b.backup_once(data, None, lambda _t: None, NOW)
        self.assertEqual([p.name for p in f.listed(backups)],
                         ["resumebot-20261112-080000Z.sqlite3.gz", "resumebot-20261121-080000Z.sqlite3.gz",
                          "resumebot-20261122-080000Z-update.sqlite3.gz"])  # the old marked one went; no nightly one did
        b.backup_once(data, None, lambda _t: None, NOW + timedelta(minutes=1))
        self.assertEqual([p.name for p in f.listed(backups) if f.is_marked(p.name)], ["resumebot-20261122-080100Z-update.sqlite3.gz"])
        self.assertEqual(len(f.listed(backups)), 3)


class Pruning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "backups"
        self.folder.mkdir()

    def touch(self, *names):
        for name in names:
            (self.folder / name).write_bytes(b"x")

    def left(self):
        return sorted(p.name for p in self.folder.iterdir())

    def test_everything_within_the_days_stays_and_older_of_every_kind_goes(self):
        self.touch("resumebot-20261120-080000Z.sqlite3.gz", "resumebot-20261116-080000Z.sqlite3.gz",  # 2 and 6 days: kept
                   "resumebot-20261114-080000Z.sqlite3.gz", "resumebot-20261114-080000Z.sqlite3", "resumebot-20261114-080000Z.dump",
                   "resumebot-20261101-120000.sqlite3", "resumebot-20261101-120000.dump")
        gone = f.prune(self.folder, 7, NOW)
        self.assertEqual(len(gone), 5)
        self.assertEqual(self.left(), ["resumebot-20261116-080000Z.sqlite3.gz", "resumebot-20261120-080000Z.sqlite3.gz"])

    def test_the_one_just_made_is_never_deleted_and_nothing_else_is_touched(self):
        self.touch("resumebot-20260101-000000Z.sqlite3.gz", "notes.txt", "resumebot-20260102-000000Z.sqlite3.gz.part")
        keep = self.folder / "resumebot-20260101-000000Z.sqlite3.gz"
        f.prune(self.folder, 1, NOW, keep=keep)
        self.assertEqual(self.left(), ["notes.txt", "resumebot-20260101-000000Z.sqlite3.gz", "resumebot-20260102-000000Z.sqlite3.gz.part"])

    def test_the_nightly_prune_never_deletes_a_marked_backup(self):
        self.touch("resumebot-20260101-000000Z-update.sqlite3.gz", "resumebot-20260102-000000Z.sqlite3.gz", "resumebot-20261121-000000Z.sqlite3.gz")
        gone = f.prune(self.folder, 7, NOW)
        self.assertEqual([p.name for p in gone], ["resumebot-20260102-000000Z.sqlite3.gz"])
        self.assertEqual(self.left(), ["resumebot-20260101-000000Z-update.sqlite3.gz", "resumebot-20261121-000000Z.sqlite3.gz"])

    def test_the_update_prune_deletes_only_older_marked_backups(self):
        self.touch("resumebot-20261101-000000Z-update.sqlite3.gz", "resumebot-20261110-000000Z-update.sqlite3.gz",
                   "resumebot-20261101-000000Z.sqlite3.gz", "resumebot-20261125-000000Z-update.sqlite3.gz")
        new = self.folder / "resumebot-20261122-000000Z-update.sqlite3.gz"
        new.write_bytes(b"x")
        gone = f.prune_update(self.folder, new)
        self.assertEqual(len(gone), 2)
        self.assertEqual(self.left(), ["resumebot-20261101-000000Z.sqlite3.gz", "resumebot-20261122-000000Z-update.sqlite3.gz",
                                       "resumebot-20261125-000000Z-update.sqlite3.gz"])  # a newer marked one is not the new one's to delete

    def test_the_only_backup_is_never_deleted(self):
        self.touch("resumebot-20260101-000000Z.sqlite3.gz")
        self.assertEqual(f.prune(self.folder, 1, NOW), [])
        self.assertEqual(self.left(), ["resumebot-20260101-000000Z.sqlite3.gz"])

    def test_a_new_backup_under_half_the_old_ones_size_prunes_nothing(self):
        (self.folder / "resumebot-20261101-000000Z-update.sqlite3.gz").write_bytes(b"x" * 100)
        (self.folder / "resumebot-20261102-000000Z.sqlite3.gz").write_bytes(b"x" * 100)
        small = self.folder / "resumebot-20261122-000000Z-update.sqlite3.gz"
        small.write_bytes(b"x" * 49)
        self.assertEqual(f.prune_update(self.folder, small), [])
        self.assertEqual(f.prune(self.folder, 7, NOW, keep=small), [])
        small.write_bytes(b"x" * 50)
        self.assertEqual(len(f.prune_update(self.folder, small)), 1)

    def test_a_file_the_app_did_not_make_survives_every_prune(self):
        self.touch("notes.txt", "resumebot-backup.sqlite3.gz", "my-resumebot-20260101-000000Z-update.sqlite3.gz", "resumebot-20260101-000000Z-update.sqlite3.gz.part")
        new = self.folder / "resumebot-20261122-000000Z-update.sqlite3.gz"
        new.write_bytes(b"x")
        f.prune_update(self.folder, new)
        f.prune(self.folder, 1, NOW, keep=new)
        self.assertEqual(len(self.left()), 5)

    def test_nothing_outside_the_folder_is_touched(self):
        outside = self.folder.parent / "resumebot-20260101-000000Z.sqlite3.gz"
        outside.write_bytes(b"x")
        f.prune(self.folder, 1, NOW)
        self.assertTrue(outside.exists())

    def test_a_marked_name_is_found_and_ordered_by_its_stamp(self):
        self.touch("resumebot-20261122-080000Z-update.sqlite3.gz")
        self.assertEqual(f.stamp_name("sqlite3.gz", NOW, marked=True), "resumebot-20261122-080000Z-update.sqlite3.gz")
        self.assertTrue(f.is_marked("resumebot-20261122-080000Z-update.sqlite3.gz"))
        self.assertFalse(f.is_marked("resumebot-20261122-080000Z.sqlite3.gz"))
        self.assertEqual(f.made_at("resumebot-20261122-080000Z-update.sqlite3.gz"), NOW)
        self.assertEqual(len(f.listed(self.folder)), 1)

    def test_a_missing_folder_has_no_backups(self):
        self.assertEqual(f.listed(self.folder / "nope"), [])


class PostgresBackup(unittest.TestCase):
    def test_a_postgresql_url_still_runs_pg_dump_into_a_dump_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / ".env").write_text("JOBSEARCH_DATABASE_URL=postgresql+asyncpg://u:p@127.0.0.1:5433/resumebot\n", encoding="utf-8")
            calls = []

            def run(cmd, **kwargs):
                calls.append(Path(cmd[0]).name)
                if Path(cmd[0]).name == "pg_dump":
                    out = next(a for a in cmd if a.startswith("--file=")).split("=", 1)[1]
                    Path(out).write_bytes(b"dump")
                return mock.Mock(returncode=0, stdout=b"toc", stderr=b"")

            with mock.patch.object(b.base, "find_pg_tool", side_effect=lambda name, *a: name), \
                    mock.patch.object(b.base, "run", side_effect=run), mock.patch.object(b.base, "restrict_to_user"):
                status = b.backup_once(data, None, lambda _text: None)
            self.assertEqual(status, 0)
            self.assertEqual(calls, ["pg_dump", "pg_restore"])
            self.assertEqual(len(f.listed(data / "backups")), 1)

    def test_the_update_s_dump_deletes_no_older_backup_the_days_kept_are_the_nightly_rule_s(self):
        """Deep review 2, item 63: the update's pg_dump path pruned every backup older than a fixed 7 days, though the
        update's script never deletes a nightly backup (the days kept are the user's setting, read by the nightly one)."""
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / ".env").write_text("JOBSEARCH_DATABASE_URL=postgresql+asyncpg://u:p@127.0.0.1:5433/resumebot\n", encoding="utf-8")
            old = data / "backups" / f.stamp_name("dump", datetime.now(UTC) - timedelta(days=30))
            old.parent.mkdir()
            old.write_bytes(b"old dump")

            def run(cmd, **kwargs):
                if Path(cmd[0]).name == "pg_dump":
                    out = next(a for a in cmd if a.startswith("--file=")).split("=", 1)[1]
                    Path(out).write_bytes(b"dump dump")
                return mock.Mock(returncode=0, stdout=b"toc", stderr=b"")

            with mock.patch.object(b.base, "find_pg_tool", side_effect=lambda name, *a: name),                     mock.patch.object(b.base, "run", side_effect=run), mock.patch.object(b.base, "restrict_to_user"):
                self.assertEqual(b.backup_once(data, None, lambda _text: None), 0)
            self.assertTrue(old.exists(), "a 30 day old backup is not the update's to delete")
            self.assertEqual(len(f.listed(data / "backups")), 2)

    def test_a_missing_env_stops_with_exit_status_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(b.main(["--data-dir", tmp]), 2)


class BackupNames(unittest.TestCase):
    """A name is stamped in UTC, so a change of the machine's clock or zone cannot put a newer backup before an older
    one; names made before that (local clock, no Z) are still found and pruned."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def touch(self, *names):
        for name in names:
            (self.folder / name).write_bytes(b"x")

    def test_a_name_is_the_utc_moment_with_a_z(self):
        zone = timezone(timedelta(hours=13))
        self.assertEqual(f.stamp_name("dump", datetime(2026, 11, 8, 4, 30, 5, tzinfo=zone)), "resumebot-20261107-153005Z.dump")
        self.assertEqual(f.stamp_name("sqlite3.gz", datetime(2026, 11, 8, 15, 30, 5, tzinfo=UTC)), "resumebot-20261108-153005Z.sqlite3.gz")
        self.assertTrue(f.COMPRESSED_NAME.fullmatch(f.stamp_name()))
        self.assertTrue(f.DUMP_NAME.fullmatch(f.stamp_name("dump")))

    def test_old_and_new_names_of_every_kind_are_found(self):
        self.touch("resumebot-20261021-120000.dump", "resumebot-20261022-120000Z.dump", "resumebot-20261021-120000.sqlite3",
                   "resumebot-20261023-120000Z.sqlite3.gz", "notes.txt")
        self.assertEqual(len(f.listed(self.folder)), 4)
        self.assertEqual([p.name for p in f.listed(self.folder, f.SQLITE_NAME)], ["resumebot-20261021-120000.sqlite3"])

    def test_a_name_orders_by_its_moment_and_a_name_with_no_stamp_sorts_first(self):
        self.assertLess(f.made_at("resumebot-20261108-000000Z.dump"), f.made_at("resumebot-20261108-000001Z.dump"))
        self.assertEqual(f.made_at("notes.txt"), datetime.min.replace(tzinfo=UTC))

    def test_two_backups_in_the_hour_the_clocks_go_back_get_different_names(self):
        first = f.stamp_name("dump", datetime(2026, 11, 1, 5, 50, tzinfo=UTC))  # 01:50 EDT in a zone that falls back
        second = f.stamp_name("dump", datetime(2026, 11, 1, 6, 10, tzinfo=UTC))  # 01:10 EST, twenty minutes later
        self.assertLess(first, second)


if __name__ == "__main__":
    unittest.main()
