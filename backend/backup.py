"""Automatic backups and restore drills for the AlgoClimb runtime.

Standalone operator tool (standard library only; it deliberately does NOT import
``db``/``main``, which would open the production database read-write):

    python backend/backup.py backup     # create one archive now
    python backend/backup.py verify     # restore drill of the newest archive
    python backend/backup.py run        # one scheduler pass (for cron)
    python backend/backup.py daemon     # scheduler loop (Compose service `backup`)
    python backend/backup.py status     # operator view; exit code 1 on any problem

What one archive contains
- ``runtime/algoclimb.db`` — copied with the SQLite online backup API through a
  read-only connection (never a plain file copy of a database with an open WAL);
- ``runtime/*.json`` — room snapshots and custom tasks, copied *before* the database
  so the database is never older than the snapshots that reference it;
- ``config/config.json`` and the private bank/explanations when present;
- ``manifest.json`` — checksums, table counts and non-secret restore parameters.

The restore drill unpacks an archive into a throwaway directory, starts the
application there on a loopback port with a scrubbed environment, signs in with a
probe account that exists only in that copy, lists the reports and reads answers.
It never opens the production runtime and never restores anything over live data.

All settings are environment variables (see ``Config.from_env`` and
``docs/deployment.md``); RPO/RTO targets and the storage location are configurable.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent  # backend/
PROJECT = BASE.parent

FORMAT = 1
DB_NAME = "algoclimb.db"
ARCHIVE_PREFIX = "algoclimb-backup-"
ARCHIVE_SUFFIX = ".tar.gz"
ARCHIVE_RE = re.compile(r"^algoclimb-backup-(\d{8}T\d{6}Z)(?:-\d+)?\.tar\.gz$")
STATUS_NAME = "status.json"
LOCK_NAME = ".lock"
STAGING_PREFIX = ".staging-"
MB = 1024 * 1024

# Имена переменных окружения, значения которых нужны для восстановления. В манифест
# попадают значения только несекретных; для секретных — лишь факт «задано/не задано».
RESTORE_ENV_PUBLIC = (
    "PUBLIC_URL",
    "HOST_IP",
    "PORT",
    "BIND_IP",
    "FORWARDED_ALLOW_IPS",
    "QR_ROTATION",
    "QR_INTERVAL",
    "DOCS",
    "GSHEETS",
    "TASK_BANK_PATH",
    "EXPLANATIONS_PATH",
    "CONFIG_PATH",
    "RUNTIME_DIR",
)
RESTORE_ENV_SECRET = ("TEACHER_KEY",)


class BackupError(Exception):
    """A failure whose message is safe to show to the operator and to store."""


class Busy(BackupError):
    """Another run holds the lock; its own outcome is what gets recorded."""


# ------------------------------------------------------------------ настройки
def _number(env, name, default, minimum=0.0):
    raw = (env.get(name) or "").strip()
    if not raw:
        return float(default)
    try:
        value = float(raw)
    except ValueError:
        raise BackupError(f"{name} must be a number") from None
    if value < minimum or value != value or value == float("inf"):
        raise BackupError(f"{name} must be a finite number not below {minimum:g}")
    return value


def _first_existing(*candidates):
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


@dataclass
class Config:
    runtime_dir: Path
    backup_dir: Path
    status_path: Path
    offsite_dir: Path | None = None
    config_path: Path | None = None
    bank_path: Path | None = None
    explanations_path: Path | None = None
    drill_dir: Path | None = None
    rpo_hours: float = 24.0  # допустимая потеря данных: возраст последней удачной копии
    rto_minutes: float = 30.0  # целевое время учебного восстановления
    interval_hours: float = 24.0  # как часто делать копию (по умолчанию = RPO)
    verify_interval_hours: float = 24.0  # как часто проверять восстановление
    retention_days: float = 30.0
    max_bytes: int = 2048 * MB  # предел места под архивы (в каждом хранилище)
    min_free_bytes: int = 64 * MB  # резерв свободного места после копии
    retry_minutes: float = 15.0
    poll_seconds: float = 60.0
    start_timeout: float = 60.0

    @classmethod
    def from_env(cls, env=None) -> Config:
        env = os.environ if env is None else env
        runtime = Path((env.get("RUNTIME_DIR") or "").strip() or BASE / "data" / "runtime")
        backup_dir = Path((env.get("BACKUP_DIR") or "").strip() or BASE / "data" / "backups")
        status = (env.get("BACKUP_STATUS_PATH") or "").strip()
        offsite = (env.get("BACKUP_OFFSITE_DIR") or "").strip()
        drill = (env.get("BACKUP_DRILL_DIR") or "").strip()
        include_private = (env.get("BACKUP_INCLUDE_BANK") or "1").strip() != "0"
        rpo = _number(env, "BACKUP_RPO_HOURS", 24, 0.01)
        config_path = _first_existing(
            (env.get("CONFIG_PATH") or "").strip(), BASE / "config" / "config.json"
        )
        bank = explanations = None
        if include_private:
            bank = _first_existing(
                (env.get("TASK_BANK_PATH") or "").strip(),
                PROJECT / "secrets" / "task-bank.json",
                BASE / "data" / "task-bank.json",
            )
            explanations = _first_existing(
                (env.get("EXPLANATIONS_PATH") or "").strip(),
                PROJECT / "secrets" / "explanations.json",
                BASE / "data" / "explanations.json",
            )
        return cls(
            runtime_dir=runtime,
            backup_dir=backup_dir,
            status_path=Path(status) if status else backup_dir / STATUS_NAME,
            offsite_dir=Path(offsite) if offsite else None,
            config_path=config_path,
            bank_path=bank,
            explanations_path=explanations,
            drill_dir=Path(drill) if drill else None,
            rpo_hours=rpo,
            rto_minutes=_number(env, "BACKUP_RTO_MINUTES", 30, 0.01),
            interval_hours=_number(env, "BACKUP_INTERVAL_HOURS", rpo, 0.01),
            verify_interval_hours=_number(env, "BACKUP_VERIFY_INTERVAL_HOURS", 24, 0.01),
            retention_days=_number(env, "BACKUP_RETENTION_DAYS", 30, 0.01),
            max_bytes=int(_number(env, "BACKUP_MAX_MB", 2048, 1) * MB),
            min_free_bytes=int(_number(env, "BACKUP_MIN_FREE_MB", 64, 0) * MB),
            retry_minutes=_number(env, "BACKUP_RETRY_MINUTES", 15, 0),
            poll_seconds=_number(env, "BACKUP_POLL_SECONDS", 60, 1),
        )

    def public(self):
        """Effective non-secret settings, shown by `status`."""
        return {
            "runtimeDir": str(self.runtime_dir),
            "backupDir": str(self.backup_dir),
            "offsiteDir": str(self.offsite_dir) if self.offsite_dir else None,
            "rpoHours": self.rpo_hours,
            "rtoMinutes": self.rto_minutes,
            "intervalHours": self.interval_hours,
            "verifyIntervalHours": self.verify_interval_hours,
            "retentionDays": self.retention_days,
            "maxBytes": self.max_bytes,
        }


# ------------------------------------------------------------------ утилиты
def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_error(error):
    """Text for logs/status that cannot carry request bodies, tokens or app output."""
    if isinstance(error, BackupError):
        return str(error)
    if isinstance(error, OSError):
        where = f" ({error.filename})" if error.filename else ""
        return f"{type(error).__name__}: {error.strerror or 'I/O error'}{where}"
    if isinstance(error, sqlite3.Error):
        return f"SQLite error: {type(error).__name__}"
    return f"unexpected {type(error).__name__}"


def sha256_stream(source):
    digest = hashlib.sha256()
    for chunk in iter(lambda: source.read(1 << 20), b""):
        digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path):
    with open(path, "rb") as source:
        return sha256_stream(source)


def _fsync_dir(path):
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_private(path, data: bytes):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as target:
        target.write(data)
        target.flush()
        os.fsync(target.fileno())


def _copy_private(source, target):
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out, open(source, "rb") as src:
        shutil.copyfileobj(src, out, 1 << 20)
        out.flush()
        os.fsync(out.fileno())


def ensure_private_dir(path, strict=True):
    """Create a directory only its owner can enter; refuse a shared one."""
    path = Path(path)
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not path.is_dir():
            raise NotADirectoryError(20, "Not a directory", str(path))
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)
        mode = path.stat().st_mode & 0o777
    except OSError as error:
        raise BackupError(f"backup storage is unavailable: {safe_error(error)}") from None
    if strict and mode & 0o077:
        raise BackupError(f"backup directory {path} is accessible to other users (mode {mode:o})")
    if not os.access(path, os.W_OK | os.X_OK):
        raise BackupError(f"backup storage is not writable: {path}")
    return path


@contextlib.contextmanager
def locked(cfg):
    """One backup/drill at a time: overlapping runs would fight over retention."""
    ensure_private_dir(cfg.backup_dir)
    try:
        fd = os.open(cfg.backup_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        raise BackupError(f"backup storage is unavailable: {safe_error(error)}") from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy("another backup or restore drill is already running") from None
        yield
    finally:
        os.close(fd)


def archive_time(name):
    match = ARCHIVE_RE.match(name)
    if not match:
        return None
    try:
        parsed = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc).timestamp()


def list_archives(directory):
    """[(name, created_ts, bytes)] oldest first; only files this tool named."""
    found = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return found
    for entry in entries:
        created = archive_time(entry.name)
        if created is None or not entry.is_file(follow_symlinks=False):
            continue
        found.append((entry.name, created, entry.stat(follow_symlinks=False).st_size))
    found.sort(key=lambda item: (item[1], item[0]))
    return found


# ------------------------------------------------------------------ состояние
def load_status(cfg):
    try:
        data = json.loads(cfg.status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_status(cfg, status):
    status["version"] = FORMAT
    data = json.dumps(status, ensure_ascii=False, indent=2).encode()
    cfg.status_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.status_path.with_name(cfg.status_path.name + ".tmp")
    try:
        _write_private(tmp, data)
        os.replace(tmp, cfg.status_path)
    except OSError:
        # На заполненном диске временный файл не создать; перезапись на месте
        # обычно удаётся (блоки уже выделены) — ошибка должна попасть в статус.
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        _write_private(cfg.status_path, data)


def _record(cfg, status):
    """Persist status; a failure to do so must never hide the original error."""
    try:
        save_status(cfg, status)
        return True
    except OSError as error:
        print(f"backup: cannot write status file: {safe_error(error)}", file=sys.stderr)
        return False


def _sync_index(cfg, status):
    known = status.get("archives") if isinstance(status.get("archives"), dict) else {}
    index = {}
    for name, created, size in list_archives(cfg.backup_dir):
        entry = dict(known.get(name) or {})
        entry.update(createdAt=iso(created), bytes=size)
        index[name] = entry
    status["archives"] = index


# ------------------------------------------------------------------ создание копии
def _source_files(cfg):
    """Runtime JSON files (room snapshots, custom tasks) -> {name: sha256}."""
    result = {}
    for entry in sorted(os.scandir(cfg.runtime_dir), key=lambda e: e.name):
        if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
            with contextlib.suppress(FileNotFoundError):  # снимок комнаты могли удалить
                result[entry.name] = sha256_file(entry.path)
    return result


def _backup_database(source_path, target_path):
    """Consistent copy through the SQLite backup API; the source is opened read-only."""
    uri = "file:" + urllib.parse.quote(str(source_path)) + "?mode=ro"
    source = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        target = sqlite3.connect(str(target_path))
        try:
            source.backup(target)  # pages=-1: одна согласованная транзакция чтения
            # Копия должна быть одним самодостаточным файлом без -wal/-shm.
            target.execute("PRAGMA journal_mode = DELETE;")
            target.commit()
        finally:
            target.close()
    finally:
        source.close()


def _inspect_database(path):
    conn = sqlite3.connect("file:" + urllib.parse.quote(str(path)) + "?mode=ro", uri=True)
    try:
        check = conn.execute("PRAGMA integrity_check;").fetchall()
        if check != [("ok",)]:
            raise BackupError("database copy failed the SQLite integrity check")
        tables = {}
        names = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for (name,) in names:
            quoted = '"' + name.replace('"', '""') + '"'
            tables[name] = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
        return {
            "sqliteVersion": sqlite3.sqlite_version,
            "userVersion": conn.execute("PRAGMA user_version;").fetchone()[0],
            "tables": dict(sorted(tables.items())),
        }
    finally:
        conn.close()


def _restore_params(env):
    values: dict[str, Any] = {name: env.get(name) or "" for name in RESTORE_ENV_PUBLIC}
    for name in RESTORE_ENV_SECRET:
        values[name] = {"set": bool(env.get(name))}  # значение секрета в архив не пишем
    return {
        "env": values,
        "note": "Secret values are not stored; restore them from the private .env copy.",
    }


def plan_prune(archives, incoming_bytes, now, cfg, protected=()):
    """Names to delete so that retention and the size limit hold after adding a new archive.

    Raises before anything is deleted when the limit cannot be met — the caller then
    fails the backup instead of silently dropping the only verified copy.
    """
    cutoff = now - cfg.retention_days * 86400
    delete, kept = [], []
    for name, created, size in archives:
        if created < cutoff and name not in protected:
            delete.append(name)
        else:
            kept.append((name, created, size))
    total = sum(size for _, _, size in kept) + incoming_bytes
    for name, _, size in list(kept):
        if total <= cfg.max_bytes:
            break
        if name in protected:
            continue
        delete.append(name)
        total -= size
    if total > cfg.max_bytes:
        raise BackupError(
            f"size limit BACKUP_MAX_MB={cfg.max_bytes // MB} is too small for the new archive "
            f"({incoming_bytes} bytes) together with the last verified copy"
        )
    return delete


def _free_bytes(path):
    return shutil.disk_usage(path).free


def _estimate_bytes(cfg):
    total = 0
    for suffix in ("", "-wal"):
        with contextlib.suppress(OSError):
            total += os.path.getsize(str(cfg.runtime_dir / DB_NAME) + suffix)
    for entry in os.scandir(cfg.runtime_dir):
        if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
            total += entry.stat().st_size
    for extra in (cfg.config_path, cfg.bank_path, cfg.explanations_path):
        if extra:
            with contextlib.suppress(OSError):
                total += os.path.getsize(extra)
    return total


def _archive_name(directory, now):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    name = f"{ARCHIVE_PREFIX}{stamp}{ARCHIVE_SUFFIX}"
    counter = 1
    while (directory / name).exists():
        name = f"{ARCHIVE_PREFIX}{stamp}-{counter}{ARCHIVE_SUFFIX}"
        counter += 1
    return name


def _check_archive(path):
    """Re-read a written archive and compare every member with its manifest."""
    with tarfile.open(path, "r:gz") as tar:
        member = tar.extractfile("manifest.json")
        if member is None:
            raise BackupError("archive has no manifest")
        manifest = json.loads(member.read().decode())
        for item in manifest["files"]:
            source = tar.extractfile(item["path"])
            if source is None:
                raise BackupError("archive is missing a file listed in its manifest")
            if sha256_stream(source) != item["sha256"]:
                raise BackupError("archive content does not match its manifest")
    return manifest


def create_backup(cfg, now=None, env=None, protected=()):
    """Build, validate and publish one archive. Returns its description.

    Nothing is reported as a success until the archive has been written, flushed,
    re-read and renamed into place; any error removes the partial files.
    """
    now = time.time() if now is None else now
    env = os.environ if env is None else env
    db_path = cfg.runtime_dir / DB_NAME
    if not db_path.is_file():
        raise BackupError(f"database not found: {db_path}")
    ensure_private_dir(cfg.backup_dir)
    for stale in cfg.backup_dir.glob(STAGING_PREFIX + "*"):  # остатки прерванных запусков
        shutil.rmtree(stale, ignore_errors=True)

    needed = _estimate_bytes(cfg) * 2 + cfg.min_free_bytes
    free = _free_bytes(cfg.backup_dir)
    if free < needed:
        raise BackupError(
            f"not enough free space in {cfg.backup_dir}: {free} bytes free, {needed} required"
        )

    staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=cfg.backup_dir))
    try:
        runtime = staging / "runtime"
        stable = False
        for _ in range(3):
            shutil.rmtree(runtime, ignore_errors=True)
            runtime.mkdir(mode=0o700)
            # Сначала снимки комнат, затем БД: база не может оказаться старее
            # снимка, который ссылается на её сессии (как при обычном рестарте).
            before = _source_files(cfg)
            for name in before:
                with contextlib.suppress(FileNotFoundError):
                    _copy_private(cfg.runtime_dir / name, runtime / name)
            _backup_database(db_path, runtime / DB_NAME)
            copied = {
                p.name: sha256_file(p) for p in sorted(runtime.iterdir()) if p.name != DB_NAME
            }
            if copied == _source_files(cfg):
                stable = True
                break
        database = _inspect_database(runtime / DB_NAME)

        extras = (
            (cfg.config_path, "config/config.json"),
            (cfg.bank_path, "private/task-bank.json"),
            (cfg.explanations_path, "private/explanations.json"),
        )
        for source, relative in extras:
            if source:
                (staging / relative).parent.mkdir(mode=0o700, exist_ok=True)
                _copy_private(source, staging / relative)

        files = []
        for path in sorted(p for p in staging.rglob("*") if p.is_file()):
            relative = path.relative_to(staging).as_posix()
            files.append(
                {"path": relative, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
            )
        manifest = {
            "format": FORMAT,
            "createdAt": iso(now),
            "database": database,
            "snapshotsStable": stable,
            "restoreParams": _restore_params(env),
            "files": files,
        }
        _write_private(staging / "manifest.json", json.dumps(manifest, indent=2).encode())

        packed = staging / "archive.tmp"
        fd = os.open(packed, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                for relative in ["manifest.json"] + [item["path"] for item in files]:
                    info = tar.gettarinfo(str(staging / relative), arcname=relative)
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mode = 0o600
                    with open(staging / relative, "rb") as source_file:
                        tar.addfile(info, source_file)
            raw.flush()
            os.fsync(raw.fileno())
        _check_archive(packed)
        size = packed.stat().st_size
        digest = sha256_file(packed)

        # План удаления считаем до публикации: если лимит невыполним — копия
        # считается неудачной, а старые архивы остаются на месте.
        doomed = plan_prune(list_archives(cfg.backup_dir), size, now, cfg, protected)
        name = _archive_name(cfg.backup_dir, now)
        os.replace(packed, cfg.backup_dir / name)
        _fsync_dir(cfg.backup_dir)
        for old in doomed:
            with contextlib.suppress(OSError):
                os.unlink(cfg.backup_dir / old)
        return {
            "archive": name,
            "at": iso(now),
            "ts": now,
            "bytes": size,
            "sha256": digest,
            "snapshotsStable": stable,
            "tables": database["tables"],
            "pruned": doomed,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def copy_offsite(cfg, name, digest, now):
    """Copy a finished archive to the independent storage and prove it arrived intact."""
    if cfg.offsite_dir is None:
        return None
    if not cfg.offsite_dir.is_dir():
        # Не создаём каталог сами: отсутствие точки монтирования — это авария
        # хранилища, а не повод молча писать на локальный диск.
        raise BackupError(f"off-site storage is unavailable: {cfg.offsite_dir}")
    with contextlib.suppress(OSError):
        os.chmod(cfg.offsite_dir, 0o700)
    source = cfg.backup_dir / name
    size = source.stat().st_size
    try:
        free = _free_bytes(cfg.offsite_dir)
        if free < size + cfg.min_free_bytes:
            raise BackupError(f"not enough free space in off-site storage: {free} bytes free")
        doomed = plan_prune(
            [item for item in list_archives(cfg.offsite_dir) if item[0] != name],
            size,
            now,
            cfg,
        )
        tmp = cfg.offsite_dir / (".incoming-" + name)
        try:
            _copy_private(source, tmp)
            if sha256_file(tmp) != digest:
                raise BackupError("off-site copy does not match the local archive")
            os.replace(tmp, cfg.offsite_dir / name)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        _fsync_dir(cfg.offsite_dir)
        for old in doomed:
            with contextlib.suppress(OSError):
                os.unlink(cfg.offsite_dir / old)
    except OSError as error:
        raise BackupError(f"off-site storage failed: {safe_error(error)}") from None
    return {"archive": name, "at": iso(now), "ts": now}


def run_backup(cfg, now=None, env=None):
    """Create a backup and record the outcome. Returns True only for a full success."""
    now = time.time() if now is None else now
    status: dict[str, Any] = {}
    try:
        with locked(cfg):
            status = load_status(cfg)
            # Отметка «начато» пишется до работы: если процесс убьют или диск
            # переполнится, оператор увидит незавершённую попытку, а не тишину.
            status["lastAttempt"] = {"startedAt": iso(now), "startedTs": now, "ok": None}
            save_status(cfg, status)
            verified = (status.get("lastVerified") or {}).get("archive")
            result = create_backup(cfg, now, env, protected={verified} if verified else ())
            status["lastAttempt"].update(
                ok=True, finishedAt=iso(time.time()), archive=result["archive"], error=None
            )
            status["lastSuccess"] = {
                key: result[key]
                for key in ("archive", "at", "ts", "bytes", "sha256", "snapshotsStable", "tables")
            }
            _sync_index(cfg, status)
            status["archives"][result["archive"]]["sha256"] = result["sha256"]
            ok = True
            if cfg.offsite_dir is not None:
                offsite = dict(status.get("offsite") or {})
                offsite.update(lastAttemptAt=iso(now), lastAttemptTs=now)
                try:
                    copied = copy_offsite(cfg, result["archive"], result["sha256"], now)
                    offsite.update(ok=True, error=None, lastSuccess=copied)
                except (BackupError, OSError) as error:
                    offsite.update(ok=False, error=safe_error(error))
                    ok = False
                    print(f"backup: {offsite['error']}", file=sys.stderr)
                status["offsite"] = offsite
            if not _record(cfg, status):
                return False
            print(
                f"backup: created {result['archive']} ({result['bytes']} bytes"
                + (f", removed {len(result['pruned'])} old" if result["pruned"] else "")
                + ")"
            )
            return ok
    except Busy as error:
        print(f"backup: skipped: {error}", file=sys.stderr)
        return False
    except Exception as error:
        message = safe_error(error)
        print(f"backup: FAILED: {message}", file=sys.stderr)
        if status.get("lastAttempt"):
            status["lastAttempt"].update(ok=False, finishedAt=iso(time.time()), error=message)
        else:
            status = load_status(cfg)
            status["lastAttempt"] = {
                "startedAt": iso(now),
                "startedTs": now,
                "finishedAt": iso(time.time()),
                "ok": False,
                "error": message,
            }
        _record(cfg, status)
        return False


# ------------------------------------------------------------------ учебное восстановление
def _new_secret():
    return secrets.token_urlsafe(24)


def _inside(path, parent):
    path, parent = Path(path).resolve(), Path(parent).resolve()
    return path == parent or parent in path.parents


def _extract(archive, target):
    """Unpack only plain files with safe relative names into a private directory."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                parts = Path(member.name).parts
                expected = parts == ("manifest.json",) or (
                    len(parts) == 2 and parts[0] in ("runtime", "config", "private")
                )
                source = tar.extractfile(member) if expected and member.isfile() else None
                if source is None or ".." in parts:
                    raise BackupError("archive contains an unexpected entry")
                destination = target.joinpath(*parts)
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)
    except (tarfile.TarError, EOFError, zlib.error):
        raise BackupError("archive is damaged") from None
    except OSError as error:
        raise BackupError(f"archive cannot be unpacked: {safe_error(error)}") from None


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _drill_env(work, port, teacher_key):
    """A scrubbed environment: no production secrets, paths only inside the drill copy."""
    config = work / "config" / "config.json"
    bank = work / "private" / "task-bank.json"
    explanations = work / "private" / "explanations.json"
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(work),
        "TMPDIR": str(work),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "RUNTIME_DIR": str(work / "runtime"),
        "CONFIG_PATH": str(config if config.is_file() else BASE / "config" / "config.example.json"),
        "TASK_BANK_PATH": str(bank if bank.is_file() else BASE / "data" / "task-bank.example.json"),
        "EXPLANATIONS_PATH": str(explanations if explanations.is_file() else work / "none.json"),
        "TEACHER_KEY": teacher_key,
        "PUBLIC_URL": f"http://127.0.0.1:{port}",
        "PORT": str(port),
        "QR_ROTATION": "0",
        "GSHEETS": "0",
        "DEBUG": "0",
    }


def _password_hash(password):
    # Тот же формат, что accounts.password_hash (salt:pbkdf2-sha256, 600000 итераций).
    salt = secrets.token_hex(16)
    return (
        salt + ":" + hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 600000).hex()
    )


def _request(opener, url, body=None, timeout=15):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode() or "null")
    except urllib.error.HTTPError as error:
        # Тело ответа и URL с параметрами в сообщение не попадают.
        raise BackupError(
            f"restored application answered HTTP {error.code} to {urllib.parse.urlsplit(url).path}"
        ) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise BackupError(
            f"restored application did not answer {urllib.parse.urlsplit(url).path}"
        ) from None


def _drill_clock():
    """Clock that times a restore drill against the RTO target.

    Kept apart from the start-up deadline below so tests can substitute the
    measured duration instead of depending on how fast the machine is.
    """
    return time.monotonic()


def verify_archive(cfg, archive_path, expected_sha256=None):
    """Restore one archive into an isolated directory and exercise the application.

    Reads only the archive. The working directory is private, lives outside the
    production runtime and is removed afterwards, whatever the outcome.
    """
    archive_path = Path(archive_path)
    started = _drill_clock()
    if not archive_path.is_file():
        raise BackupError(f"archive not found: {archive_path.name}")
    if expected_sha256 and sha256_file(archive_path) != expected_sha256:
        raise BackupError("archive checksum differs from the one recorded at creation")
    if cfg.drill_dir is not None:
        if _inside(cfg.drill_dir, cfg.runtime_dir):
            raise BackupError("restore drill directory must be outside the production runtime")
        cfg.drill_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = Path(tempfile.mkdtemp(prefix="algoclimb-restore-drill-", dir=cfg.drill_dir)).resolve()
    process = None
    log = None
    try:
        if _inside(work, cfg.runtime_dir) or _inside(cfg.runtime_dir, work):
            raise BackupError("restore drill directory must be outside the production runtime")
        os.chmod(work, 0o700)
        _extract(archive_path, work)
        try:
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            listed = [(item["path"], item["sha256"]) for item in manifest["files"]]
            expected_tables = dict(manifest["database"]["tables"])
        except (OSError, ValueError, KeyError, TypeError):
            raise BackupError("archive manifest is missing or unreadable") from None
        for relative, digest in listed:
            path = work / relative
            if not _inside(path, work) or not path.is_file() or sha256_file(path) != digest:
                raise BackupError("restored files do not match the archive manifest")
        restored_db = work / "runtime" / DB_NAME
        if not restored_db.is_file():
            raise BackupError("archive does not contain the database")
        try:
            tables = _inspect_database(restored_db)["tables"]
        except sqlite3.Error:
            raise BackupError("restored database cannot be read") from None
        if tables != expected_tables:
            raise BackupError("restored database row counts differ from the manifest")

        port = _free_port()
        base = f"http://127.0.0.1:{port}"
        log = open(work / "app.log", "wb")  # noqa: SIM115 — закрывается в finally
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--app-dir",
                str(BASE),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--ws",
                "wsproto",
            ],
            cwd=work,
            env=_drill_env(work, port, _new_secret()),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
        )
        deadline = time.monotonic() + cfg.start_timeout
        while True:
            if process.poll() is not None:
                # Вывод приложения намеренно не показываем: в нём бывают ключи.
                raise BackupError(
                    f"restored application exited during startup (code {process.returncode})"
                )
            try:
                with opener.open(base + "/healthz", timeout=1):
                    break
            except (urllib.error.URLError, OSError):
                if time.monotonic() > deadline:
                    raise BackupError("restored application did not become healthy") from None
                time.sleep(0.1)

        # Вход проверяем пробной учётной записью, которая существует только в
        # этой копии: настоящие пароли не нужны и нигде не используются.
        password = _new_secret()
        probe = "restore-drill-" + secrets.token_hex(6)
        conn = sqlite3.connect(str(restored_db), timeout=30)
        try:
            conn.execute(
                "INSERT INTO users(id,email,name,subject,password,role,sections) "
                "VALUES(?,?,?,?,?,'admin','[]')",
                (probe, probe + "@drill.invalid", "Restore drill", "", _password_hash(password)),
            )
            conn.commit()
            sessions = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            busiest = conn.execute(
                "SELECT session_id, COUNT(*) FROM answers WHERE session_id IN "
                "(SELECT id FROM sessions ORDER BY id DESC LIMIT 200) "
                "GROUP BY session_id ORDER BY COUNT(*) DESC, session_id DESC LIMIT 1"
            ).fetchone()
        except sqlite3.Error:
            raise BackupError("restored database does not accept the probe account") from None
        finally:
            conn.close()

        signed_in = _request(
            opener,
            base + "/api/workspace/login",
            {"email": probe + "@drill.invalid", "password": password},
        )
        if not isinstance(signed_in, dict) or signed_in.get("id") != probe:
            raise BackupError("sign-in to the restored application failed")
        reports = _request(opener, base + "/api/workspace/sessions")
        if not isinstance(reports, list) or len(reports) != min(sessions, 200):
            raise BackupError("restored report list does not match the database")
        answers_read = 0
        if busiest:
            report = _request(opener, f"{base}/api/workspace/sessions/{int(busiest[0])}")
            answers = report.get("answers") if isinstance(report, dict) else None
            if not isinstance(answers, list) or len(answers) != busiest[1]:
                raise BackupError("answers read from the restored report do not match")
            answers_read = len(answers)
        elapsed = round(_drill_clock() - started, 2)
        return {
            "restoreSeconds": elapsed,
            "rtoMet": elapsed <= cfg.rto_minutes * 60,
            "checks": {
                "files": len(listed),
                "login": True,
                "reports": len(reports),
                "answersRead": answers_read,
            },
            "archiveCreatedAt": manifest.get("createdAt"),
        }
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if log is not None:
            log.close()
        shutil.rmtree(work, ignore_errors=True)


def run_verify(cfg, archive=None, now=None):
    """Drill the given (or newest) archive and record the outcome."""
    now = time.time() if now is None else now
    status: dict[str, Any] = {}
    try:
        with locked(cfg):
            status = load_status(cfg)
            if archive is None:
                available = list_archives(cfg.backup_dir)
                if not available:
                    raise BackupError("there is no archive to verify")
                archive = available[-1][0]
            archive = Path(archive).name
            if archive_time(archive) is None:
                raise BackupError("not a backup archive name")
            status["lastVerifyAttempt"] = {
                "startedAt": iso(now),
                "startedTs": now,
                "archive": archive,
                "ok": None,
            }
            save_status(cfg, status)
            known = (status.get("archives") or {}).get(archive) or {}
            result = verify_archive(cfg, cfg.backup_dir / archive, known.get("sha256"))
            status["lastVerifyAttempt"].update(ok=True, finishedAt=iso(time.time()), error=None)
            status["lastVerified"] = {
                "archive": archive,
                "at": iso(now),
                "ts": now,
                "archiveTs": archive_time(archive),
                **result,
            }
            _sync_index(cfg, status)
            if archive in status["archives"]:
                status["archives"][archive]["verifiedAt"] = iso(now)
            if not _record(cfg, status):
                return False
            print(
                f"verify: {archive} restored in an isolated copy in {result['restoreSeconds']}s "
                f"(sign-in ok, {result['checks']['reports']} reports, "
                f"{result['checks']['answersRead']} answers read)"
            )
            if not result["rtoMet"]:
                print(f"verify: slower than the RTO target of {cfg.rto_minutes:g} min")
                return False
            return True
    except Busy as error:
        print(f"verify: skipped: {error}", file=sys.stderr)
        return False
    except Exception as error:
        message = safe_error(error)
        print(f"verify: FAILED: {message}", file=sys.stderr)
        if status.get("lastVerifyAttempt"):
            status["lastVerifyAttempt"].update(ok=False, finishedAt=iso(time.time()), error=message)
        else:
            status = load_status(cfg)
            status["lastVerifyAttempt"] = {
                "startedAt": iso(now),
                "startedTs": now,
                "finishedAt": iso(time.time()),
                "ok": False,
                "error": message,
            }
        _record(cfg, status)
        return False


# ------------------------------------------------------------------ статус и расписание
def _age(seconds):
    if seconds < 5400:
        return f"{max(0, round(seconds / 60))} min"
    if seconds < 172800:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} d"


def _grace(seconds):
    return max(900.0, seconds * 0.1)


def evaluate(status, cfg, now=None):
    """Problems an operator must act on; an empty list is the only 'healthy' answer."""
    now = time.time() if now is None else now
    problems = []
    # Каталог здесь не создаём: пропавшая точка монтирования должна быть видна.
    if not cfg.backup_dir.is_dir() or not os.access(cfg.backup_dir, os.W_OK | os.X_OK):
        problems.append(f"backup storage is unavailable or not writable: {cfg.backup_dir}")
    elif cfg.backup_dir.stat().st_mode & 0o077:
        problems.append(f"backup directory {cfg.backup_dir} is accessible to other users")
    if cfg.offsite_dir is not None and not cfg.offsite_dir.is_dir():
        problems.append(f"off-site storage is unavailable: {cfg.offsite_dir}")
    if not status:
        problems.append("no backup status recorded yet (or the status file is unreadable)")
        return problems

    attempt = status.get("lastAttempt") or {}
    success = status.get("lastSuccess") or {}
    if attempt.get("ok") is False:
        problems.append(
            f"last backup attempt ({attempt.get('startedAt')}) failed: {attempt.get('error')}"
        )
    elif attempt.get("ok") is None and attempt and now - attempt.get("startedTs", 0) > 3600:
        problems.append(f"backup attempt started at {attempt.get('startedAt')} never finished")
    if not success:
        problems.append("no successful backup yet")
    else:
        age = now - success.get("ts", 0)
        rpo = cfg.rpo_hours * 3600
        if age > rpo + _grace(rpo):
            problems.append(
                f"last successful backup is {_age(age)} old; RPO target is {cfg.rpo_hours:g} h"
            )
        path = cfg.backup_dir / str(success.get("archive"))
        try:
            intact = path.stat().st_size == success.get("bytes")
        except OSError:
            intact = False
        if not intact:
            problems.append(f"archive of the last successful backup is missing: {path.name}")

    verify_attempt = status.get("lastVerifyAttempt") or {}
    verified = status.get("lastVerified") or {}
    if verify_attempt.get("ok") is False:
        problems.append(
            f"last restore drill ({verify_attempt.get('startedAt')}, "
            f"{verify_attempt.get('archive', 'no archive')}) failed: {verify_attempt.get('error')}"
        )
    elif (
        verify_attempt.get("ok") is None
        and verify_attempt
        and now - verify_attempt.get("startedTs", 0) > 3600
    ):
        problems.append(
            f"restore drill started at {verify_attempt.get('startedAt')} never finished"
        )
    if not verified:
        problems.append("no backup has passed a restore drill yet")
    else:
        limit = (cfg.verify_interval_hours + cfg.interval_hours) * 3600
        age = now - verified.get("ts", 0)
        if age > limit + _grace(limit):
            problems.append(f"last passed restore drill is {_age(age)} old")
        if verified.get("rtoMet") is False:
            problems.append(
                f"restore drill took {verified.get('restoreSeconds')} s; "
                f"RTO target is {cfg.rto_minutes:g} min"
            )

    if cfg.offsite_dir is not None:
        offsite = status.get("offsite") or {}
        copied = offsite.get("lastSuccess") or {}
        if offsite.get("ok") is False:
            problems.append(f"off-site copy failed: {offsite.get('error')}")
        if not copied:
            problems.append("no off-site copy yet")
        else:
            age = now - copied.get("ts", 0)
            rpo = cfg.rpo_hours * 3600
            if age > rpo + _grace(rpo):
                problems.append(f"last off-site copy is {_age(age)} old")
    return problems


def render_status(status, cfg, problems, now=None):
    now = time.time() if now is None else now
    success = status.get("lastSuccess") or {}
    verified = status.get("lastVerified") or {}
    lines = ["AlgoClimb backups: " + ("OK" if not problems else "ATTENTION REQUIRED")]
    if verified:
        lines.append(
            f"  Last VERIFIED copy:   {verified.get('at')} ({_age(now - verified.get('ts', 0))} ago)"
            f" — {verified.get('archive')}, restored in {verified.get('restoreSeconds')} s"
        )
    else:
        lines.append("  Last VERIFIED copy:   none")
    if success:
        lines.append(
            f"  Last successful copy: {success.get('at')} ({_age(now - success.get('ts', 0))} ago)"
            f" — {success.get('archive')}, {success.get('bytes')} bytes"
        )
    else:
        lines.append("  Last successful copy: none")
    if cfg.offsite_dir is not None:
        copied = (status.get("offsite") or {}).get("lastSuccess") or {}
        lines.append(f"  Last off-site copy:   {copied.get('at') or 'none'} → {cfg.offsite_dir}")
    archives = list_archives(cfg.backup_dir)
    lines.append(
        f"  Stored: {len(archives)} archive(s), {sum(a[2] for a in archives)} bytes in "
        f"{cfg.backup_dir} (limit {cfg.max_bytes // MB} MB, retention {cfg.retention_days:g} d)"
    )
    lines.append(
        f"  Targets: RPO {cfg.rpo_hours:g} h, RTO {cfg.rto_minutes:g} min, "
        f"drill every {cfg.verify_interval_hours:g} h"
    )
    for problem in problems:
        lines.append("  PROBLEM: " + problem)
    return "\n".join(lines)


def backup_due(status, cfg, now):
    attempt = status.get("lastAttempt") or {}
    if attempt.get("ok") is False and now - attempt.get("startedTs", 0) < cfg.retry_minutes * 60:
        return False
    success = status.get("lastSuccess") or {}
    return not success or now - success.get("ts", 0) >= cfg.interval_hours * 3600


def verify_due(status, cfg, now):
    archives = list_archives(cfg.backup_dir)
    if not archives:
        return False
    newest, newest_ts, _ = archives[-1]
    attempt = status.get("lastVerifyAttempt") or {}
    if attempt.get("ok") is False and now - attempt.get("startedTs", 0) < cfg.retry_minutes * 60:
        return False
    verified = status.get("lastVerified") or {}
    if not verified:
        return True
    if verified.get("archive") == newest:
        return False
    # Сравниваем времена создания архивов, а не запуска проверки: иначе ночная
    # проверка «уезжала» бы на длительность самой проверки и срабатывала через раз.
    return newest_ts - (verified.get("archiveTs") or 0) >= cfg.verify_interval_hours * 3600 * 0.9


def run_due(cfg, now=None):
    """One scheduler pass. Returns False if something that ran has failed."""
    now = time.time() if now is None else now
    ok = True
    if backup_due(load_status(cfg), cfg, now):
        ok = run_backup(cfg, now) and ok
    if verify_due(load_status(cfg), cfg, now):
        ok = run_verify(cfg, now=now) and ok
    return ok


def daemon(cfg):
    def stop(*_):
        raise SystemExit(0)  # через исключение: finally остановит учебный сервер

    signal.signal(signal.SIGTERM, stop)
    print(
        f"backup: scheduler started — every {cfg.interval_hours:g} h into {cfg.backup_dir}, "
        f"restore drill every {cfg.verify_interval_hours:g} h",
        flush=True,
    )
    while True:
        try:
            run_due(cfg)
        except Exception as error:  # планировщик не должен умирать от одной ошибки
            print(f"backup: scheduler error: {safe_error(error)}", file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        time.sleep(cfg.poll_seconds)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="backup.py", description="AlgoClimb backups and restore drills"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backup", help="create one archive now")
    verify = commands.add_parser("verify", help="restore drill in an isolated copy")
    verify.add_argument("--archive", help="archive file name (default: newest)")
    commands.add_parser("run", help="one scheduler pass: back up / drill if due")
    commands.add_parser("daemon", help="scheduler loop")
    show = commands.add_parser("status", help="show state; exit code 1 on problems")
    show.add_argument("--json", action="store_true")
    show.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    os.umask(0o077)
    try:
        cfg = Config.from_env()
    except BackupError as error:
        print(f"backup: {error}", file=sys.stderr)
        return 2
    if args.command == "backup":
        return 0 if run_backup(cfg) else 1
    if args.command == "verify":
        return 0 if run_verify(cfg, args.archive) else 1
    if args.command == "run":
        return 0 if run_due(cfg) else 1
    if args.command == "daemon":
        daemon(cfg)
        return 0
    status = load_status(cfg)
    problems = evaluate(status, cfg)
    if args.json:
        print(
            json.dumps(
                {"ok": not problems, "problems": problems, "config": cfg.public(), **status},
                ensure_ascii=False,
                indent=2,
            )
        )
    elif not args.quiet:
        print(render_status(status, cfg, problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
