"""
Хранилище на SQLite — источник правды (Python-порт db.js).

Схема идентична Node-версии, поэтому файл data/algoclimb.db совместим между
бэкендами. История сессий, ответов, результатов и событий сохраняется на диске
(в примонтированном на VPS томе) и переживает перезапуск приложения.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Рантайм-данные (БД, логи сессий) — в backend/data/runtime/ (том Docker).
BASE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("RUNTIME_DIR") or BASE / "data" / "runtime")
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "algoclimb.db"

backend = "sqlite"
_lock = threading.Lock()
_conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode = WAL;")
# В режиме WAL synchronous=NORMAL безопасен для целостности (БД не портится при
# сбое питания, теряются максимум последние транзакции) и убирает fsync на каждый
# commit. Запись ответа идёт синхронно в event loop под game.lock, поэтому
# fsync на каждый ответ на медленном диске VPS тормозил весь класс.
_conn.execute("PRAGMA synchronous = NORMAL;")
_conn.executescript(
    """
    CREATE TABLE IF NOT EXISTS sessions (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      date TEXT, stream INTEGER, status TEXT, started_at TEXT, finished_at TEXT
    );
    CREATE TABLE IF NOT EXISTS attendance (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id INTEGER, nick TEXT, icon TEXT, ip TEXT, joined_at TEXT
    );
    CREATE TABLE IF NOT EXISTS answers (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id INTEGER, nick TEXT, task_id TEXT, correct INTEGER,
      duration_ms INTEGER, submitted_at TEXT
    );
    CREATE TABLE IF NOT EXISTS results (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id INTEGER, nick TEXT, base_points INTEGER,
      multiplier REAL, total REAL, place INTEGER
    );
    CREATE TABLE IF NOT EXISTS events (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id INTEGER, nick TEXT, kind TEXT, at TEXT
    );
    -- Диагностика связи: один интервал = одна потеря связи участника (ended_at
    -- NULL — не вернулся). Только ник сессии, без IP, user agent и секретов.
    CREATE TABLE IF NOT EXISTS connection_intervals (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id INTEGER, nick TEXT, started_at TEXT, ended_at TEXT,
      recovery_ms INTEGER, cause TEXT, close_code INTEGER, client_reason TEXT,
      attempts INTEGER NOT NULL DEFAULT 0, flaps INTEGER NOT NULL DEFAULT 0,
      app_version TEXT
    );
    CREATE TABLE IF NOT EXISTS connection_stats (
      session_id INTEGER, nick TEXT, app_version TEXT,
      hb_n INTEGER, hb_sum INTEGER, hb_max INTEGER,
      ack_n INTEGER, ack_sum INTEGER, ack_max INTEGER, redelivered INTEGER,
      PRIMARY KEY (session_id, nick)
    );
    CREATE TABLE IF NOT EXISTS session_metadata (
      session_id INTEGER PRIMARY KEY, metadata_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS developer_keys (
      id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
      created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
      revoked INTEGER NOT NULL DEFAULT 0
    );
    -- Аналитика (list_sessions) считает подзапросы по session_id для каждой
    -- сессии; без индексов это полный перебор всей истории ответов.
    CREATE INDEX IF NOT EXISTS idx_answers_session ON answers(session_id);
    CREATE INDEX IF NOT EXISTS idx_attendance_session ON attendance(session_id);
    CREATE INDEX IF NOT EXISTS idx_results_session ON results(session_id);
    CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id);
    CREATE INDEX IF NOT EXISTS idx_conn_intervals_session ON connection_intervals(session_id);
    """
)
_conn.commit()

# Отдельное соединение для чтения аналитики. Запросы статистики выполняются в
# фоновом потоке; в режиме WAL читатель не блокирует писателя, поэтому запись
# ответов студентов (в event loop) не ждёт, пока учитель смотрит статистику.
_read_lock = threading.Lock()
_read_conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
_read_conn.row_factory = sqlite3.Row


def _now():
    return datetime.now(timezone.utc).isoformat()


def _exec(sql, args=()):
    with _lock:
        cur = _conn.execute(sql, args)
        _conn.commit()
        return cur


def _all(sql, args=()):
    with _read_lock:
        return [dict(r) for r in _read_conn.execute(sql, args).fetchall()]


def wipe_all():
    with _lock:
        for t in (
            "answers",
            "results",
            "events",
            "attendance",
            "connection_intervals",
            "connection_stats",
            "session_metadata",
            "sessions",
        ):
            _conn.execute("DELETE FROM " + t + ";")
        try:
            _conn.execute("DELETE FROM sqlite_sequence;")
        except sqlite3.Error:
            pass
        _conn.commit()
        # wipe_all теперь вызывается из фонового потока — VACUUM тоже под lock.
        try:
            _conn.execute("VACUUM;")
        except sqlite3.Error:
            pass
    return True


def create_session(stream, metadata=None):
    date = _now()[:10]
    with _lock, _conn:
        cur = _conn.execute(
            "INSERT INTO sessions(date,stream,status,started_at) VALUES(?,?,?,?)",
            (date, stream, "lobby", None),
        )
        sid = cur.lastrowid
        if metadata is not None:
            _conn.execute(
                "INSERT INTO session_metadata VALUES (?,?)",
                (sid, json.dumps(metadata, ensure_ascii=False)),
            )
        return sid


def set_session_status(sid, status):
    ts = _now()
    _exec("UPDATE sessions SET status=? WHERE id=?", (status, sid))
    col = "started_at" if status == "running" else "finished_at" if status == "finished" else None
    if col:
        # col — из фиксированного набора выше (started_at/finished_at), инъекция невозможна.
        _exec(f"UPDATE sessions SET {col}=? WHERE id=?", (ts, sid))


def set_session_stream(sid, stream):
    _exec("UPDATE sessions SET stream=? WHERE id=?", (stream, sid))


def record_attendance(sid, nick, icon, ip):
    _exec(
        "INSERT INTO attendance(session_id,nick,icon,ip,joined_at) VALUES(?,?,?,?,?)",
        (sid, nick, icon, ip, _now()),
    )


def record_answer(sid, nick, task_id, correct, duration_ms):
    _exec(
        "INSERT INTO answers(session_id,nick,task_id,correct,duration_ms,submitted_at) VALUES(?,?,?,?,?,?)",
        (sid, nick, task_id, 1 if correct else 0, duration_ms, _now()),
    )


def record_result(sid, nick, base, mult, total, place):
    _exec(
        "INSERT INTO results(session_id,nick,base_points,multiplier,total,place) VALUES(?,?,?,?,?,?)",
        (sid, nick, base, mult, total, place),
    )


def record_event(sid, nick, kind):
    _exec("INSERT INTO events(session_id,nick,kind,at) VALUES(?,?,?,?)", (sid, nick, kind, _now()))


# ------------------------------------------------------------------ диагностика связи
# Повторный обрыв не позже FLAP_MS после возвращения продолжает тот же интервал:
# «мигающая» сеть — одно отключение, а не несколько пострадавших.
FLAP_MS = 10_000
CONN_CAUSES = ("closed", "stale", "send_failed", "socket_error", "server_restart")


def _parse_iso(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _ms_between(start, end):
    a, b = _parse_iso(start), _parse_iso(end)
    return max(0, int((b - a).total_seconds() * 1000)) if a and b else None


def open_connection_interval(sid, nick, cause=None, close_code=None):
    """Start (or continue) an outage. cause is None when nothing was observed."""
    if cause not in CONN_CAUSES:
        cause = None
    if not isinstance(close_code, int) or not 1000 <= close_code <= 4999:
        close_code = None
    with _lock, _conn:
        row = _conn.execute(
            "SELECT id FROM connection_intervals WHERE session_id=? AND nick=? AND ended_at IS NULL "
            "ORDER BY id DESC LIMIT 1",
            (sid, nick),
        ).fetchone()
        if row:
            return row["id"]
        last = _conn.execute(
            "SELECT id,ended_at FROM connection_intervals WHERE session_id=? AND nick=? "
            "ORDER BY id DESC LIMIT 1",
            (sid, nick),
        ).fetchone()
        now = _now()
        gap = _ms_between(last["ended_at"], now) if last and last["ended_at"] else None
        if gap is not None and gap <= FLAP_MS:
            _conn.execute(
                "UPDATE connection_intervals SET ended_at=NULL, recovery_ms=NULL, flaps=flaps+1, "
                "cause=COALESCE(cause,?), close_code=COALESCE(close_code,?) WHERE id=?",
                (cause, close_code, last["id"]),
            )
            return last["id"]
        cur = _conn.execute(
            "INSERT INTO connection_intervals(session_id,nick,started_at,cause,close_code) "
            "VALUES(?,?,?,?,?)",
            (sid, nick, now, cause, close_code),
        )
        return cur.lastrowid


def close_connection_interval(
    sid, nick, client_reason=None, app_version=None, attempts=0, outage_ms=0
):
    """The participant is back. Without an open interval a client-reported outage is recorded."""
    with _lock, _conn:
        now = _now()
        row = _conn.execute(
            "SELECT id,started_at,attempts FROM connection_intervals WHERE session_id=? AND nick=? "
            "AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
            (sid, nick),
        ).fetchone()
        outage_ms = outage_ms if isinstance(outage_ms, int) and 0 < outage_ms <= 3_600_000 else 0
        if row is None:
            if not outage_ms:
                return None
            # The server never saw the loss (dead socket replaced by the new one).
            started = (datetime.now(timezone.utc) - timedelta(milliseconds=outage_ms)).isoformat()
            cur = _conn.execute(
                "INSERT INTO connection_intervals(session_id,nick,started_at,ended_at,recovery_ms,"
                "client_reason,attempts,app_version) VALUES(?,?,?,?,?,?,?,?)",
                (sid, nick, started, now, outage_ms, client_reason, max(1, attempts), app_version),
            )
            return cur.lastrowid
        recovery = max(_ms_between(row["started_at"], now) or 0, outage_ms)
        _conn.execute(
            "UPDATE connection_intervals SET ended_at=?, recovery_ms=?, client_reason=?, "
            "attempts=?, app_version=COALESCE(?,app_version) WHERE id=?",
            (
                now,
                recovery,
                client_reason,
                max(attempts, row["attempts"] or 0, 1),
                app_version,
                row["id"],
            ),
        )
        return row["id"]


def save_connection_stats(sid, nick, diag):
    """Aggregated, bounded latency numbers (written on disconnect and at session end)."""
    if not isinstance(diag, dict):
        return
    _exec(
        "INSERT OR REPLACE INTO connection_stats(session_id,nick,app_version,hb_n,hb_sum,hb_max,"
        "ack_n,ack_sum,ack_max,redelivered) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            sid,
            nick,
            diag.get("version"),
            diag.get("hbN", 0),
            diag.get("hbSum", 0),
            diag.get("hbMax", 0),
            diag.get("ackN", 0),
            diag.get("ackSum", 0),
            diag.get("ackMax", 0),
            diag.get("redelivered", 0),
        ),
    )


def connection_report(sid):
    """Per-session summary: who came back, who did not, who simply never answered."""
    intervals = _all(
        "SELECT nick,started_at AS startedAt,ended_at AS endedAt,recovery_ms AS recoveryMs,"
        "cause,close_code AS closeCode,client_reason AS clientReason,attempts,flaps,"
        "app_version AS appVersion FROM connection_intervals WHERE session_id=? ORDER BY id",
        (sid,),
    )
    stats = _all(
        "SELECT nick,app_version AS appVersion,hb_n AS hbN,hb_sum AS hbSum,hb_max AS hbMax,"
        "ack_n AS ackN,ack_sum AS ackSum,ack_max AS ackMax,redelivered FROM connection_stats "
        "WHERE session_id=?",
        (sid,),
    )
    nicks = [r["nick"] for r in _all("SELECT nick FROM attendance WHERE session_id=?", (sid,))]
    answered = {
        r["nick"] for r in _all("SELECT DISTINCT nick FROM answers WHERE session_id=?", (sid,))
    }
    by_nick = {}
    for item in intervals:
        by_nick.setdefault(item["nick"], []).append(item)
    returned, not_returned = [], []
    for nick, items in by_nick.items():
        (not_returned if any(i["endedAt"] is None for i in items) else returned).append(nick)
    unanswered = [n for n in nicks if n not in answered]
    times = [
        i["recoveryMs"] for nick in returned for i in by_nick[nick] if i["recoveryMs"] is not None
    ]
    return {
        "intervals": intervals,
        "stats": stats,
        "summary": {
            "affected": len(by_nick),
            "returned": sorted(returned),
            "notReturned": sorted(not_returned),
            # Silence is not a network failure: split by whether the person ever lost the link.
            "noAnswers": sorted(unanswered),
            "noAnswersStayedConnected": sorted(n for n in unanswered if n not in by_nick),
            "minRecoveryMs": min(times) if times else None,
            "maxRecoveryMs": max(times) if times else None,
            "unknownCause": sum(1 for i in intervals if not i["cause"]),
        },
    }


# ------------------------------------------------------------------ чтение для аналитики
def list_sessions(stream):
    rows = _all(
        """
        SELECT s.id, s.date, s.stream, s.status, s.started_at, s.finished_at,
          (SELECT COUNT(*) FROM attendance a WHERE a.session_id=s.id) AS students,
          (SELECT COUNT(*) FROM answers an WHERE an.session_id=s.id) AS answers,
          (SELECT COALESCE(SUM(an.correct),0) FROM answers an WHERE an.session_id=s.id) AS correct,
          (SELECT AVG(r.total) FROM results r WHERE r.session_id=s.id) AS avgScore
        FROM sessions s ORDER BY s.id DESC
        """
    )
    if stream is not None:
        rows = [r for r in rows if r["stream"] == stream]
    return rows


def task_stats(stream):
    if stream is not None:
        return _all(
            """
            SELECT a.task_id AS taskId, COUNT(*) AS attempts,
              COALESCE(SUM(a.correct),0) AS correct, AVG(a.duration_ms) AS avgMs
            FROM answers a JOIN sessions s ON s.id=a.session_id
            WHERE s.stream=? GROUP BY a.task_id ORDER BY attempts DESC, taskId ASC
            """,
            (stream,),
        )
    return _all(
        """
        SELECT task_id AS taskId, COUNT(*) AS attempts,
          COALESCE(SUM(correct),0) AS correct, AVG(duration_ms) AS avgMs
        FROM answers GROUP BY task_id ORDER BY attempts DESC, taskId ASC
        """
    )


def _stream_session_ids(stream):
    if stream is None:
        return None
    return {r["id"] for r in _all("SELECT id FROM sessions WHERE stream=?", (stream,))}


def student_stats(stream):
    answers = _all(
        "SELECT session_id AS sessionId, nick, task_id AS taskId, correct, duration_ms AS durationMs FROM answers"
    )
    for a in answers:
        a["correct"] = bool(a["correct"])
    results = _all("SELECT session_id AS sessionId, nick, total, place FROM results")
    attendance = _all("SELECT session_id AS sessionId, nick, icon FROM attendance")
    events = _all("SELECT session_id AS sessionId, nick, kind FROM events")
    sess_meta = {
        r["id"]: {"date": r["date"], "stream": r["stream"]}
        for r in _all("SELECT id, date, stream FROM sessions")
    }

    allowed = _stream_session_ids(stream)
    if allowed is not None:
        answers = [a for a in answers if a["sessionId"] in allowed]
        results = [r for r in results if r["sessionId"] in allowed]
        attendance = [a for a in attendance if a["sessionId"] in allowed]
        events = [e for e in events if e["sessionId"] in allowed]
    return _aggregate_students(answers, results, attendance, events, sess_meta)


def _aggregate_students(answers, results, attendance, events, sess_meta):
    m = {}

    def get(nick):
        c = m.get(nick)
        if not c:
            c = {
                "nick": nick,
                "icon": "",
                "sessionsSet": set(),
                "answers": 0,
                "correct": 0,
                "msSum": 0,
                "msN": 0,
                "totalSum": 0.0,
                "totalN": 0,
                "bestPlace": None,
                "tabLeaves": 0,
                "fastAnswers": 0,
                "byTask": {},
                "bySession": {},
            }
            m[nick] = c
        return c

    def sk(c, sid):
        s = c["bySession"].get(sid)
        if not s:
            s = {
                "sessionId": sid,
                "answers": 0,
                "correct": 0,
                "msSum": 0,
                "msN": 0,
                "score": None,
                "place": None,
            }
            c["bySession"][sid] = s
        return s

    for a in attendance:
        if a.get("nick") is None:
            continue
        c = get(a["nick"])
        if a.get("icon") and not c["icon"]:
            c["icon"] = a["icon"]
        if a.get("sessionId") is not None:
            c["sessionsSet"].add(a["sessionId"])

    for a in answers:
        if a.get("nick") is None:
            continue
        c = get(a["nick"])
        corr = 1 if a["correct"] else 0
        c["answers"] += 1
        c["correct"] += corr
        if isinstance(a.get("durationMs"), (int, float)):
            c["msSum"] += a["durationMs"]
            c["msN"] += 1
        if a.get("sessionId") is not None:
            c["sessionsSet"].add(a["sessionId"])
        tk = c["byTask"].get(a["taskId"]) or {"taskId": a["taskId"], "attempts": 0, "correct": 0}
        tk["attempts"] += 1
        tk["correct"] += corr
        c["byTask"][a["taskId"]] = tk
        s = sk(c, a["sessionId"])
        s["answers"] += 1
        s["correct"] += corr
        if isinstance(a.get("durationMs"), (int, float)):
            s["msSum"] += a["durationMs"]
            s["msN"] += 1

    for r in results:
        if r.get("nick") is None:
            continue
        c = get(r["nick"])
        if isinstance(r.get("total"), (int, float)):
            c["totalSum"] += r["total"]
            c["totalN"] += 1
        if r.get("place") is not None and (c["bestPlace"] is None or r["place"] < c["bestPlace"]):
            c["bestPlace"] = r["place"]
        if r.get("sessionId") is not None:
            c["sessionsSet"].add(r["sessionId"])
            s = sk(c, r["sessionId"])
            if r.get("total") is not None:
                s["score"] = r["total"]
            if r.get("place") is not None:
                s["place"] = r["place"]

    for e in events:
        if e.get("nick") is None:
            continue
        if e["kind"] == "tableave":
            get(e["nick"])["tabLeaves"] += 1
        elif e["kind"] == "fast":
            get(e["nick"])["fastAnswers"] += 1

    out = []
    for c in m.values():
        session_rows = []
        for s in c["bySession"].values():
            meta = sess_meta.get(s["sessionId"], {})
            session_rows.append(
                {
                    "sessionId": s["sessionId"],
                    "date": meta.get("date") or "",
                    "stream": meta.get("stream"),
                    "answers": s["answers"],
                    "correct": s["correct"],
                    "accuracy": round(s["correct"] / s["answers"] * 100) if s["answers"] else 0,
                    "avgMs": (s["msSum"] / s["msN"]) if s["msN"] else None,
                    "score": s["score"],
                    "place": s["place"],
                }
            )
        session_rows.sort(key=lambda r: r["sessionId"], reverse=True)
        out.append(
            {
                "nick": c["nick"],
                "icon": c["icon"],
                "sessions": len(c["sessionsSet"]),
                "answers": c["answers"],
                "correct": c["correct"],
                "accuracy": round(c["correct"] / c["answers"] * 100) if c["answers"] else 0,
                "avgMs": (c["msSum"] / c["msN"]) if c["msN"] else None,
                "avgScore": (c["totalSum"] / c["totalN"]) if c["totalN"] else None,
                "bestPlace": c["bestPlace"],
                "tabLeaves": c["tabLeaves"],
                "fastAnswers": c["fastAnswers"],
                "taskRows": list(c["byTask"].values()),
                "sessionRows": session_rows,
            }
        )
    out.sort(key=lambda a: (a["accuracy"], -a["answers"]))
    return out


def attendance_map(stream):
    rows = _all("SELECT session_id AS sessionId, nick, icon FROM attendance")
    allowed = _stream_session_ids(stream)
    if allowed is not None:
        rows = [a for a in rows if a["sessionId"] in allowed]
    m = {}
    for a in rows:
        if not a or a.get("nick") is None:
            continue
        c = m.get(a["nick"])
        if not c:
            c = {"nick": a["nick"], "icon": a.get("icon") or "", "set": set()}
            m[a["nick"]] = c
        if a.get("icon") and not c["icon"]:
            c["icon"] = a["icon"]
        if a.get("sessionId") is not None:
            c["set"].add(a["sessionId"])
    res = [{"nick": c["nick"], "icon": c["icon"], "sessionIds": list(c["set"])} for c in m.values()]
    res.sort(key=lambda a: a["nick"])
    return res


def get_session_metadata(sid):
    rows = _all("SELECT metadata_json FROM session_metadata WHERE session_id=?", (sid,))
    return json.loads(rows[0]["metadata_json"]) if rows else None


def create_developer_key(key_id, digest, name, created_at, expires_at):
    _exec(
        "INSERT INTO developer_keys(id,token_hash,name,created_at,expires_at) VALUES(?,?,?,?,?)",
        (key_id, digest, name, created_at, expires_at),
    )


def developer_key_valid(digest, now):
    return bool(
        _all(
            "SELECT id FROM developer_keys WHERE token_hash=? AND revoked=0 AND expires_at>?",
            (digest, now),
        )
    )


def revoke_developer_key(key_id):
    return _exec("UPDATE developer_keys SET revoked=1 WHERE id=?", (key_id,)).rowcount > 0


def history_sessions(limit=50, offset=0):
    return _all("SELECT * FROM sessions ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))


def history_session(sid):
    rows = _all("SELECT * FROM sessions WHERE id=?", (sid,))
    return rows[0] if rows else None


def history_records(sid, kind, limit=100, offset=0):
    columns = {
        "results": "nick,total,place,base_points,multiplier",
        "answers": "nick,task_id,correct,duration_ms,submitted_at,answer_text,points",
        "attendance": "nick,icon,joined_at",
        "events": "nick,kind,at",
    }
    if kind not in columns:
        raise ValueError("Unknown history record type")
    order = "place,id" if kind == "results" else "id"
    return _all(
        f"SELECT {columns[kind]} FROM {kind} WHERE session_id=? ORDER BY {order} LIMIT ? OFFSET ?",
        (sid, limit, offset),
    )


def history_task_ids(sid):
    return [
        r["task_id"]
        for r in _all("SELECT DISTINCT task_id FROM answers WHERE session_id=? ORDER BY id", (sid,))
    ]


def finish_session(sid, ranking):
    """Publish final status and the whole ranking together for concurrent readers."""
    with _lock, _conn:
        _conn.execute("DELETE FROM results WHERE session_id=?", (sid,))
        _conn.executemany(
            "INSERT INTO results(session_id,nick,base_points,multiplier,total,place) VALUES(?,?,?,?,?,?)",
            [
                (sid, row["nick"], 0, 1, row["score"], index + 1)
                for index, row in enumerate(ranking)
            ],
        )
        _conn.execute(
            "UPDATE sessions SET status='finished',finished_at=? WHERE id=?", (_now(), sid)
        )
