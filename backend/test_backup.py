"""Backups: SQLite backup API, retention and limits, honest failure status, isolated drills.

Everything runs against a throwaway runtime built from fictional data. The module under
test never imports ``db``/``main``, so these tests cannot touch a real runtime either.
"""

import contextlib
import errno
import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import backup

BACKEND = Path(__file__).resolve().parent
OWNER_PASSWORD = "fixture-owner-long-password"
ENV_SECRET = "PROD-TEACHER-KEY-MUST-NOT-LEAK"
CONFIG_SECRET = "CONFIG-TEACHER-KEY-MUST-NOT-LEAK"

# Строим runtime настоящими модулями приложения (реальная схема), но в отдельном
# процессе: db привязывается к RUNTIME_DIR в момент импорта.
FIXTURE = """
import json, sys
import db, accounts
db._exec(
    "INSERT INTO users(id,email,name,subject,password,role,sections) VALUES(?,?,?,?,?,'admin','[]')",
    ("owner", "owner@example.org", "Fixture Owner", "Graphs", accounts.password_hash(sys.argv[1])),
)
for number in range(3):
    sid = db.create_session(1, {"sections": [], "questions": [], "snapshot": []})
    db.set_session_status(sid, "running")
    for index in range(number + 2):
        db.record_attendance(sid, f"student{index}", "A", "127.0.0.1")
        db.record_answer(sid, f"student{index}", "demo_task", index % 2 == 0, 1200)
    db.finish_session(sid, [{"nick": "student0", "score": 10}])
(db.DATA_DIR / "room-demo.json").write_text(json.dumps({"fixture": "room snapshot"}))
(db.DATA_DIR / "custom-tasks.json").write_text("[]")
"""


def tree(path):
    """{relative name: sha256} of every file — proof that a directory was not written to."""
    result = {}
    for item in sorted(Path(path).rglob("*")):
        if item.is_file():
            result[item.relative_to(path).as_posix()] = hashlib.sha256(
                item.read_bytes()
            ).hexdigest()
    return result


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class BackupTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory(prefix="algoclimb-backup-fixture-")
        runtime = Path(cls.fixture.name) / "runtime"
        subprocess.run(
            [sys.executable, "-c", FIXTURE, OWNER_PASSWORD],
            cwd=BACKEND,
            env={"PATH": os.environ.get("PATH", ""), "RUNTIME_DIR": str(runtime)},
            check=True,
        )
        cls.fixture_runtime = runtime

    @classmethod
    def tearDownClass(cls):
        cls.fixture.cleanup()

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="algoclimb-backup-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.runtime = self.root / "runtime"
        shutil.copytree(self.fixture_runtime, self.runtime)
        self.store = self.root / "backups"
        self.config_file = self.root / "config.json"
        example = json.loads((BACKEND / "config/config.example.json").read_text())
        example["teacherKey"] = CONFIG_SECRET
        self.config_file.write_text(json.dumps(example))
        self.out = io.StringIO()

    def cfg(self, **overrides):
        values = {
            "runtime_dir": self.runtime,
            "backup_dir": self.store,
            "status_path": self.store / "status.json",
            "config_path": self.config_file,
            "drill_dir": self.root / "drills",
            "min_free_bytes": 0,
        }
        values.update(overrides)
        return backup.Config(**values)

    def quiet(self):
        """Capture everything the tool prints, to assert on it and keep test output clean."""
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.redirect_stdout(self.out))
        stack.enter_context(contextlib.redirect_stderr(self.out))
        return stack

    def archives(self, directory=None):
        return [name for name, _, _ in backup.list_archives(directory or self.store)]

    def fake_archive(self, age_days, size=1000, directory=None):
        directory = directory or self.store
        backup.ensure_private_dir(directory)
        created = time.time() - age_days * 86400
        name = backup._archive_name(directory, created)
        (directory / name).write_bytes(b"x" * size)
        return name

    def read_member(self, archive, member):
        with tarfile.open(self.store / archive) as tar:
            return tar.extractfile(member).read()


class CreateTests(BackupTestCase):
    def test_archive_uses_backup_api_and_includes_snapshots_config_and_manifest(self):
        # Строка закоммичена, но лежит только в WAL: обычное копирование .db её теряет.
        writer = sqlite3.connect(self.runtime / "algoclimb.db")
        self.addCleanup(writer.close)
        writer.execute("PRAGMA wal_autocheckpoint = 0;")
        writer.execute("INSERT INTO events(session_id,nick,kind,at) VALUES(1,'wal-only','x','now')")
        writer.commit()
        naive = self.root / "naive.db"
        shutil.copy(self.runtime / "algoclimb.db", naive)
        with contextlib.closing(sqlite3.connect(naive)) as plain:
            self.assertEqual(
                plain.execute("SELECT COUNT(*) FROM events WHERE nick='wal-only'").fetchone()[0], 0
            )

        before = tree(self.runtime)
        with self.quiet(), mock.patch.dict(os.environ, {"TEACHER_KEY": ENV_SECRET}):
            self.assertTrue(backup.run_backup(self.cfg()))
        (archive,) = self.archives()

        with tarfile.open(self.store / archive) as tar:
            names = sorted(tar.getnames())
            tar.extract("runtime/algoclimb.db", self.root / "unpacked", filter="data")
        self.assertEqual(
            names,
            [
                "config/config.json",
                "manifest.json",
                "runtime/algoclimb.db",
                "runtime/custom-tasks.json",
                "runtime/room-demo.json",
            ],
        )
        with contextlib.closing(
            sqlite3.connect(self.root / "unpacked/runtime/algoclimb.db")
        ) as copy:
            self.assertEqual(
                copy.execute("SELECT COUNT(*) FROM events WHERE nick='wal-only'").fetchone()[0], 1
            )
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(
            json.loads(self.read_member(archive, "runtime/room-demo.json")),
            {"fixture": "room snapshot"},
        )

        manifest_text = self.read_member(archive, "manifest.json").decode()
        manifest = json.loads(manifest_text)
        self.assertTrue(manifest["snapshotsStable"])
        self.assertEqual(manifest["database"]["tables"]["sessions"], 3)
        self.assertEqual(manifest["database"]["tables"]["answers"], 9)
        self.assertEqual(manifest["restoreParams"]["env"]["TEACHER_KEY"], {"set": True})
        self.assertNotIn(ENV_SECRET, manifest_text)
        self.assertNotIn(ENV_SECRET, (self.store / "status.json").read_text())
        self.assertNotIn(ENV_SECRET, self.out.getvalue())

        # Источник открыт только на чтение: файлы данных production не изменились.
        after = tree(self.runtime)
        for name in ("algoclimb.db", "room-demo.json", "custom-tasks.json"):
            self.assertEqual(before[name], after[name])
        status = backup.load_status(self.cfg())
        self.assertTrue(status["lastAttempt"]["ok"])
        self.assertEqual(status["lastSuccess"]["archive"], archive)

    def test_archives_and_status_are_private(self):
        self.store.mkdir()
        os.chmod(self.store, 0o755)
        self.addCleanup(os.umask, os.umask(0))  # даже при открытой umask процесса
        with self.quiet():
            self.assertTrue(backup.run_backup(self.cfg()))
        self.assertEqual(mode(self.store), 0o700)
        self.assertEqual(mode(self.store / self.archives()[0]), 0o600)
        self.assertEqual(mode(self.store / "status.json"), 0o600)
        self.assertEqual([p.name for p in self.store.glob(".staging-*")], [])

    def test_missing_database_is_a_failure_not_an_empty_archive(self):
        (self.runtime / "algoclimb.db").unlink()
        with self.quiet():
            self.assertFalse(backup.run_backup(self.cfg()))
        self.assertEqual(self.archives(), [])
        self.assertIn("database not found", self.out.getvalue())


class RetentionTests(BackupTestCase):
    def test_expired_archives_are_removed(self):
        old = self.fake_archive(45)
        recent = self.fake_archive(3)
        with self.quiet():
            self.assertTrue(backup.run_backup(self.cfg(retention_days=30)))
        names = self.archives()
        self.assertNotIn(old, names)
        self.assertIn(recent, names)
        self.assertEqual(len(names), 2)

    def test_size_limit_removes_oldest_but_keeps_last_verified_copy(self):
        verified = self.fake_archive(5, backup.MB)
        middle = self.fake_archive(4, backup.MB)
        newer = self.fake_archive(3, backup.MB)
        cfg = self.cfg(max_bytes=int(2.5 * backup.MB))
        backup.save_status(cfg, {"lastVerified": {"archive": verified, "ts": time.time()}})
        with self.quiet():
            self.assertTrue(backup.run_backup(cfg))
        names = self.archives()
        self.assertIn(verified, names)
        self.assertNotIn(middle, names)
        self.assertIn(newer, names)
        self.assertLessEqual(
            sum(size for _, _, size in backup.list_archives(self.store)), cfg.max_bytes
        )

    def test_impossible_limit_fails_without_deleting_anything(self):
        kept = self.fake_archive(2, 5000)
        with self.quiet():
            self.assertFalse(backup.run_backup(self.cfg(max_bytes=10)))
        self.assertEqual(self.archives(), [kept])
        status = backup.load_status(self.cfg())
        self.assertFalse(status["lastAttempt"]["ok"])
        self.assertIn("BACKUP_MAX_MB", status["lastAttempt"]["error"])
        self.assertNotIn("lastSuccess", status)

    def test_plan_prune_reports_only_what_must_go(self):
        cfg = self.cfg(retention_days=10, max_bytes=250)
        now = 1_000_000_000.0
        archives = [("a", now - 20 * 86400, 100), ("b", now - 5 * 86400, 100), ("c", now, 100)]
        self.assertEqual(backup.plan_prune(archives, 100, now, cfg), ["a", "b"])
        self.assertEqual(backup.plan_prune(archives, 50, now, cfg), ["a"])
        self.assertEqual(backup.plan_prune(archives, 100, now, cfg, protected={"a"}), ["b", "c"])


class FailureTests(BackupTestCase):
    def good_backup(self):
        earlier = time.time() - 3600
        with self.quiet():
            self.assertTrue(backup.run_backup(self.cfg(), now=earlier))
        return backup.load_status(self.cfg())["lastSuccess"]

    def assert_failed_honestly(self, previous):
        cfg = self.cfg()
        status = backup.load_status(cfg)
        self.assertFalse(status["lastAttempt"]["ok"])
        self.assertTrue(status["lastAttempt"]["error"])
        self.assertEqual(status.get("lastSuccess"), previous)
        self.assertEqual(self.archives(), [previous["archive"]] if previous else [])
        self.assertEqual([p.name for p in self.store.glob(".staging-*")], [])
        problems = backup.evaluate(status, cfg)
        self.assertTrue(any("failed" in problem for problem in problems), problems)

    def test_full_disk_before_start_is_reported(self):
        previous = self.good_backup()
        with self.quiet(), mock.patch.object(backup, "_free_bytes", return_value=10):
            self.assertFalse(backup.run_backup(self.cfg()))
        self.assert_failed_honestly(previous)
        self.assertIn("not enough free space", self.out.getvalue())

    def test_disk_filling_up_while_writing_leaves_no_archive_and_no_success(self):
        full = OSError(errno.ENOSPC, "No space left on device")
        for target in ("_copy_private", "_backup_database", "_check_archive"):
            with self.subTest(target), self.quiet():
                with mock.patch.object(backup, target, side_effect=full):
                    self.assertFalse(backup.run_backup(self.cfg()))
                self.assert_failed_honestly(None)
        with self.quiet(), mock.patch("tarfile.TarFile.addfile", side_effect=full):
            self.assertFalse(backup.run_backup(self.cfg()))
        self.assert_failed_honestly(None)
        self.assertIn("No space left on device", self.out.getvalue())

    def test_failure_keeps_the_date_of_the_previous_good_copy(self):
        previous = self.good_backup()
        with (
            self.quiet(),
            mock.patch.object(
                backup, "_backup_database", side_effect=sqlite3.OperationalError("x")
            ),
        ):
            self.assertFalse(backup.run_backup(self.cfg()))
        self.assert_failed_honestly(previous)
        text = backup.render_status(
            backup.load_status(self.cfg()),
            self.cfg(),
            backup.evaluate(backup.load_status(self.cfg()), self.cfg()),
        )
        self.assertIn("ATTENTION REQUIRED", text)
        self.assertIn(previous["at"], text)

    def test_unwritable_status_file_is_not_a_success(self):
        with self.quiet():
            real = backup.save_status
            calls = []

            def flaky(cfg, status):
                calls.append(1)
                if len(calls) > 1:
                    raise OSError(errno.ENOSPC, "No space left on device")
                real(cfg, status)

            with mock.patch.object(backup, "save_status", side_effect=flaky):
                self.assertFalse(backup.run_backup(self.cfg()))
        status = backup.load_status(self.cfg())
        self.assertNotIn("lastSuccess", status)
        # Осталась только отметка «начато»; через час она сама становится проблемой.
        problems = backup.evaluate(status, self.cfg(), now=time.time() + 7200)
        self.assertTrue(any("never finished" in problem for problem in problems), problems)

    def test_unavailable_storage_fails_and_status_exits_nonzero(self):
        blocker = self.root / "not-a-directory"
        blocker.write_text("")
        cfg = self.cfg(backup_dir=blocker / "backups", status_path=blocker / "backups/status.json")
        with self.quiet():
            self.assertFalse(backup.run_backup(cfg))
            env = {"RUNTIME_DIR": str(self.runtime), "BACKUP_DIR": str(blocker / "backups")}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(backup.main(["status"]), 1)
        self.assertIn("unavailable", self.out.getvalue())
        self.assertIn("ATTENTION REQUIRED", self.out.getvalue())

    def test_shared_backup_directory_is_refused_when_it_cannot_be_closed(self):
        self.store.mkdir()
        os.chmod(self.store, 0o755)
        with self.quiet(), mock.patch("os.chmod", side_effect=PermissionError(1, "denied")):
            self.assertFalse(backup.run_backup(self.cfg()))
        self.assertEqual(self.archives(), [])
        self.assertIn("accessible to other users", self.out.getvalue())

    def test_stale_copy_and_missing_archive_are_problems(self):
        success = self.good_backup()
        cfg = self.cfg(rpo_hours=24)
        status = backup.load_status(cfg)
        fresh = backup.evaluate(status, cfg)
        self.assertFalse(any("old" in problem for problem in fresh), fresh)
        later = backup.evaluate(status, cfg, now=success["ts"] + 30 * 3600)
        self.assertTrue(any("RPO target is 24 h" in problem for problem in later), later)
        (self.store / success["archive"]).unlink()
        self.assertTrue(
            any("is missing" in problem for problem in backup.evaluate(status, cfg)),
        )

    def test_offsite_copy_and_unavailable_offsite_storage(self):
        offsite = self.root / "offsite"
        offsite.mkdir()
        cfg = self.cfg(offsite_dir=offsite)
        with self.quiet():
            self.assertTrue(backup.run_backup(cfg, now=time.time() - 7200))
        (archive,) = self.archives()
        self.assertEqual(self.archives(offsite), [archive])
        self.assertEqual(mode(offsite / archive), 0o600)
        self.assertEqual(tree(offsite)[archive], backup.load_status(cfg)["lastSuccess"]["sha256"])

        shutil.rmtree(offsite)  # хранилище «отвалилось»
        with self.quiet():
            self.assertFalse(backup.run_backup(cfg))
        status = backup.load_status(cfg)
        self.assertFalse(status["offsite"]["ok"])
        self.assertEqual(status["offsite"]["lastSuccess"]["archive"], archive)
        self.assertFalse(offsite.exists())  # точку монтирования сами не создаём
        problems = backup.evaluate(status, cfg)
        self.assertTrue(any("off-site" in problem for problem in problems), problems)

    def test_concurrent_run_is_skipped_without_overwriting_status(self):
        cfg = self.cfg()
        with self.quiet(), backup.locked(cfg):
            self.assertFalse(backup.run_backup(cfg))
        self.assertEqual(backup.load_status(cfg), {})
        self.assertIn("already running", self.out.getvalue())


class ScheduleTests(BackupTestCase):
    def test_due_rules(self):
        cfg = self.cfg(interval_hours=24, verify_interval_hours=24, retry_minutes=15)
        now = 2_000_000_000.0
        self.assertTrue(backup.backup_due({}, cfg, now))
        fresh = {"lastSuccess": {"ts": now - 3600}}
        self.assertFalse(backup.backup_due(fresh, cfg, now))
        self.assertTrue(backup.backup_due({"lastSuccess": {"ts": now - 25 * 3600}}, cfg, now))
        failed = {"lastAttempt": {"ok": False, "startedTs": now - 60}}
        self.assertFalse(backup.backup_due(failed, cfg, now))
        failed["lastAttempt"]["startedTs"] = now - 1800
        self.assertTrue(backup.backup_due(failed, cfg, now))

        self.assertFalse(backup.verify_due({}, cfg, now))  # нечего проверять
        first = self.fake_archive(1)
        self.assertTrue(backup.verify_due({}, cfg, time.time()))
        verified = {"lastVerified": {"archive": first, "archiveTs": backup.archive_time(first)}}
        self.assertFalse(backup.verify_due(verified, cfg, time.time()))
        self.fake_archive(0.5)  # новая копия раньше срока проверки
        self.assertFalse(backup.verify_due(verified, cfg, time.time()))
        self.fake_archive(0)
        self.assertTrue(backup.verify_due(verified, cfg, time.time()))

    def test_settings_come_from_environment_with_defaults(self):
        cfg = backup.Config.from_env({"RUNTIME_DIR": "/r", "BACKUP_DIR": "/b"})
        self.assertEqual((cfg.rpo_hours, cfg.interval_hours, cfg.rto_minutes), (24, 24, 30))
        self.assertEqual((cfg.retention_days, cfg.max_bytes), (30, 2048 * backup.MB))
        self.assertEqual(cfg.status_path, Path("/b/status.json"))
        self.assertIsNone(cfg.offsite_dir)
        custom = backup.Config.from_env(
            {
                "RUNTIME_DIR": "/r",
                "BACKUP_DIR": "/b",
                "BACKUP_OFFSITE_DIR": "/mnt/offsite",
                "BACKUP_RPO_HOURS": "6",
                "BACKUP_RTO_MINUTES": "10",
                "BACKUP_RETENTION_DAYS": "7",
                "BACKUP_MAX_MB": "100",
            }
        )
        self.assertEqual((custom.rpo_hours, custom.interval_hours, custom.rto_minutes), (6, 6, 10))
        self.assertEqual((custom.retention_days, custom.max_bytes), (7, 100 * backup.MB))
        self.assertEqual(custom.offsite_dir, Path("/mnt/offsite"))
        with self.assertRaises(backup.BackupError):
            backup.Config.from_env({"BACKUP_RPO_HOURS": "soon"})


class RestoreDrillTests(BackupTestCase):
    def test_drill_restores_in_isolation_and_checks_login_reports_and_answers(self):
        cfg = self.cfg()
        secrets_used = iter(["DRILL-TEACHER-KEY-SECRET", "DRILL-PROBE-PASSWORD-SECRET"])
        with self.quiet(), mock.patch.dict(os.environ, {"TEACHER_KEY": ENV_SECRET}):
            self.assertTrue(backup.run_due(cfg))  # первая копия и сразу её проверка
            production = tree(self.runtime)
            with mock.patch.object(backup, "_new_secret", side_effect=lambda: next(secrets_used)):
                self.assertTrue(backup.run_verify(cfg))
            self.assertTrue(backup.run_due(cfg))  # повторный проход ничего не ломает

        # Production не тронут вообще: тот же набор файлов с теми же хэшами.
        self.assertEqual(tree(self.runtime), production)
        self.assertEqual(list((self.root / "drills").iterdir()), [])  # копия удалена

        status = backup.load_status(cfg)
        verified = status["lastVerified"]
        self.assertEqual(verified["archive"], status["lastSuccess"]["archive"])
        self.assertEqual(
            verified["checks"], {"files": 4, "login": True, "reports": 3, "answersRead": 4}
        )
        self.assertTrue(verified["rtoMet"])
        self.assertEqual(backup.evaluate(status, cfg), [])
        rendered = backup.render_status(status, cfg, [])
        self.assertIn("AlgoClimb backups: OK", rendered)
        self.assertIn("Last VERIFIED copy:   " + verified["at"], rendered)

        with contextlib.closing(sqlite3.connect(self.runtime / "algoclimb.db")) as conn:
            owner_hash = conn.execute("SELECT password FROM users WHERE id='owner'").fetchone()[0]
            self.assertEqual(  # пробная учётная запись в production не появилась
                conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1
            )
        visible = self.out.getvalue() + (self.store / "status.json").read_text() + rendered
        for secret in (
            "DRILL-TEACHER-KEY-SECRET",
            "DRILL-PROBE-PASSWORD-SECRET",
            ENV_SECRET,
            CONFIG_SECRET,
            OWNER_PASSWORD,
            owner_hash,
            owner_hash.split(":")[1],
        ):
            self.assertNotIn(secret, visible)

    def test_drill_environment_carries_no_production_secrets(self):
        with mock.patch.dict(os.environ, {"TEACHER_KEY": ENV_SECRET, "GSHEETS": "1"}):
            env = backup._drill_env(self.root / "work", 12345, "throwaway")
        self.assertNotIn(ENV_SECRET, env.values())
        self.assertEqual(env["RUNTIME_DIR"], str(self.root / "work" / "runtime"))
        self.assertEqual((env["GSHEETS"], env["TEACHER_KEY"]), ("0", "throwaway"))
        for name in ("RUNTIME_DIR", "HOME", "TMPDIR"):
            self.assertTrue(backup._inside(env[name], self.root / "work"))

    def test_damaged_archive_fails_and_keeps_last_verified_date(self):
        cfg = self.cfg()
        with self.quiet():
            self.assertTrue(backup.run_due(cfg))
        before = backup.load_status(cfg)["lastVerified"]
        archive = self.store / before["archive"]
        data = archive.read_bytes()
        archive.write_bytes(data[: len(data) // 2])
        with self.quiet():
            self.assertFalse(backup.run_verify(cfg))
        status = backup.load_status(cfg)
        self.assertEqual(status["lastVerified"], before)
        self.assertFalse(status["lastVerifyAttempt"]["ok"])
        problems = backup.evaluate(status, cfg)
        self.assertTrue(any("restore drill" in p and "failed" in p for p in problems), problems)
        with (
            self.quiet(),
            mock.patch.dict(
                os.environ, {"RUNTIME_DIR": str(self.runtime), "BACKUP_DIR": str(self.store)}
            ),
        ):
            self.assertEqual(backup.main(["status"]), 1)
        self.assertIn("Last VERIFIED copy:   " + before["at"], self.out.getvalue())

    def test_restored_data_mismatch_is_detected(self):
        with self.quiet():
            self.assertTrue(backup.run_backup(self.cfg()))
        (name,) = self.archives()
        unpacked = self.root / "tamper"
        with tarfile.open(self.store / name) as tar:
            tar.extractall(unpacked, filter="data")
        (unpacked / "runtime/room-demo.json").write_text('{"fixture": "changed"}')
        forged = self.root / name
        with tarfile.open(forged, "w:gz") as tar:
            for path in sorted(p for p in unpacked.rglob("*") if p.is_file()):
                tar.add(path, arcname=path.relative_to(unpacked).as_posix())
        with self.assertRaisesRegex(backup.BackupError, "do not match the archive manifest"):
            backup.verify_archive(self.cfg(), forged)
        with self.assertRaisesRegex(backup.BackupError, "checksum differs"):
            backup.verify_archive(self.cfg(), forged, expected_sha256="0" * 64)

    def test_hostile_archive_entries_are_rejected(self):
        outside = self.root / "escaped.txt"
        for kind in ("traversal", "absolute", "symlink", "nested"):
            archive = self.root / f"{kind}.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo(
                    {
                        "traversal": "../escaped.txt",
                        "absolute": str(outside),
                        "symlink": "runtime/link",
                        "nested": "runtime/a/b.json",
                    }[kind]
                )
                if kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = str(outside)
                    tar.addfile(info)
                else:
                    info.size = 4
                    tar.addfile(info, io.BytesIO(b"evil"))
            with self.subTest(kind), self.assertRaises(backup.BackupError):
                backup.verify_archive(self.cfg(), archive)
            self.assertFalse(outside.exists())
        self.assertEqual(list((self.root / "drills").iterdir()), [])

    def test_drill_refuses_to_work_inside_production_runtime(self):
        with self.quiet():
            self.assertTrue(backup.run_backup(self.cfg()))
        production = tree(self.runtime)
        cfg = self.cfg(drill_dir=self.runtime / "drill")
        with self.assertRaisesRegex(backup.BackupError, "outside the production runtime"):
            backup.verify_archive(cfg, self.store / self.archives()[0])
        self.assertEqual(tree(self.runtime), production)
        self.assertFalse((self.runtime / "drill").exists())

    def drill(self, cfg, seconds):
        """Run a real drill whose measured duration is exactly ``seconds``.

        The drill itself takes about half a second here, so comparing its real
        duration with a tiny RTO depends on the machine. Only the stopwatch is
        replaced; the start-up deadline keeps using the real clock.
        """
        with (
            self.quiet(),
            mock.patch.object(backup, "_drill_clock", side_effect=[1000.0, 1000.0 + seconds]),
        ):
            return backup.run_verify(cfg)

    def test_slow_restore_is_reported_against_rto(self):
        cfg = self.cfg(rto_minutes=1)
        with self.quiet():
            self.assertTrue(backup.run_backup(cfg))
        self.assertFalse(self.drill(cfg, 61))
        status = backup.load_status(cfg)
        self.assertEqual(status["lastVerified"]["restoreSeconds"], 61)
        self.assertFalse(status["lastVerified"]["rtoMet"])
        problems = backup.evaluate(status, cfg)
        self.assertTrue(any("RTO target is 1 min" in problem for problem in problems), problems)
        self.assertIn("slower than the RTO target", self.out.getvalue())

    def test_restore_within_rto_is_not_reported(self):
        cfg = self.cfg(rto_minutes=1)
        with self.quiet():
            self.assertTrue(backup.run_backup(cfg))
        self.assertTrue(self.drill(cfg, 60))  # ровно в пределах цели
        status = backup.load_status(cfg)
        self.assertTrue(status["lastVerified"]["rtoMet"])
        self.assertEqual(backup.evaluate(status, cfg), [])


if __name__ == "__main__":
    unittest.main()
