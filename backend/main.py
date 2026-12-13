"""
AlgoClimb — FastAPI-бэкенд (порт server.js).

Синхронная модель игры: весь класс отвечает на один вопрос; раунд закрывается,
когда все ответили ИЛИ истёк таймер. Очки — за скорость, сложность и серию.
Протокол WebSocket/HTTP полностью совпадает с Node-версией, поэтому фронтенд
(public/) используется без изменений.

Запуск:  uvicorn main:app --app-dir backend --host 0.0.0.0 --port 3000
         (или через ./algoclimb — см. README.md)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import random
import re
import secrets
import socket
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

import accounts
import bank
import catalog
import db
import gsheets
import workspace
from analytics import analytics_sheets, stats_data
from developer_api import register as register_developer_api
from security import Security, is_loopback
from validation import valid_answer

connection_log = logging.getLogger("uvicorn.error")


BASE = Path(__file__).resolve().parent  # backend/
PROJECT = BASE.parent  # корень проекта
PUBLIC = PROJECT / "frontend"  # статика (было public/)

# ---------------------------------------------------------------- конфиг + env
# CONFIG_PATH — явный путь к config.json (для деплоя удобно подложить свой).
# Если реального config.json нет — берём config.example.json из репозитория.
_config_path = Path(
    (os.environ.get("CONFIG_PATH") or "").strip() or (BASE / "config" / "config.json")
)
if not _config_path.exists():
    _config_path = BASE / "config" / "config.example.json"
config = json.loads(_config_path.read_text(encoding="utf-8"))
config.setdefault("qrRotation", {})
config.setdefault("debug", {"enabled": False})
config.setdefault("gsheets", {"enabled": False})
if os.environ.get("QR_ROTATION") == "1":
    config["qrRotation"]["enabled"] = True
if os.environ.get("QR_ROTATION") == "0":
    config["qrRotation"]["enabled"] = False
if os.environ.get("QR_INTERVAL"):
    config["qrRotation"]["intervalSec"] = int(os.environ["QR_INTERVAL"])
if os.environ.get("DEBUG") == "1":
    config["debug"]["enabled"] = True
if os.environ.get("DEBUG") == "0":
    config["debug"]["enabled"] = False
if os.environ.get("GSHEETS") == "1":
    config["gsheets"]["enabled"] = True
if os.environ.get("GSHEETS") == "0":
    config["gsheets"]["enabled"] = False

PORT = int(os.environ.get("PORT") or config.get("port", 3000))
HOST_IP = (os.environ.get("HOST_IP") or "").strip()
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")

TIME = config.get("timeLimits") or {"choice": 10, "graph": 25}
SCORE = config.get("scoring") or {"base": 100, "minFraction": 0.4}
REVEAL_MS = config.get("revealMs", 1800)
AC = config.get("antiCheat") or {"fastMs": 1500, "suspectThreshold": 4}
_CONN = config.get("connection") or {}
# Сколько ждать студента, у которого только что оборвалась связь, прежде чем
# закрыть раунд досрочно «потому что все ответили». Без этого студент, который
# в момент залпа ответов переподключался (1–2 с), молча терял вопрос.
RECONNECT_GRACE_MS = int(_CONN.get("reconnectGraceMs", 8000))
# Клиент шлёт ping каждые несколько секунд. Сокет, от которого ничего не
# приходило дольше этого времени, — «мёртвый» (телефон сменил сеть, вкладку
# выгрузили, NAT забыл соединение). uvicorn с --ws wsproto сам ping не шлёт,
# поэтому без этой проверки такие сокеты живут, пока не истечёт TCP (минуты).
STALE_AFTER_S = float(_CONN.get("staleAfterSec", 30))


def gen_key():
    c = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(random.choice(c) for _ in range(8))


TEACHER_KEY = (os.environ.get("TEACHER_KEY") or config.get("teacherKey") or "").strip() or gen_key()
sec = Security(config)


# Объяснения к задачам (после игры). Приватный файл — подкладывается так же, как банк:
# EXPLANATIONS_PATH → secrets/explanations.json → backend/data/explanations.json. Нет файла — {}.
def _explanations_candidates():
    env = (os.environ.get("EXPLANATIONS_PATH") or "").strip()
    if env:
        yield Path(env)
    yield PROJECT / "secrets" / "explanations.json"
    yield BASE / "data" / "explanations.json"


EXPLAIN = {}
for _ep in _explanations_candidates():
    try:
        if _ep.exists():
            EXPLAIN = json.loads(_ep.read_text(encoding="utf-8"))
            break
    except Exception:
        EXPLAIN = {}

CUSTOM_FILE = db.DATA_DIR / "custom-tasks.json"
# Снимок состояния живой сессии (ростер, очки, текущий вопрос, фаза). Лежит в
# примонтированном runtime/ — переживает краш/перезапуск/пересборку контейнера.
# Пишется периодически во время игры; при старте процесс восстанавливает сессию,
# чтобы падение посреди пары не обнуляло занятие в пустое лобби.
SNAPSHOT_FILE = db.DATA_DIR / "session-state.json"


def time_limit_for(task):
    # Переопределение на уровне задачи: поле timeLimit (в секундах) в банке
    # перекрывает глобальный лимит по типу. Нужно, например, для блоков с
    # длинными условиями (код в вопросе), где 15 с на чтение мало.
    override = task.get("timeLimit") if task else None
    if override is not None:
        try:
            secs = int(override)
            if secs > 0:
                return secs * 1000
        except (TypeError, ValueError):
            pass
    quick = task["type"] in ("choice", "blank")
    return (TIME["choice"] if quick else TIME["graph"]) * 1000


_LOCAL_IPS_CACHE: list[str] | None = None


def cached_local_ips():
    # getaddrinfo(gethostname()) может надолго заблокировать event loop (DNS).
    # build_qr вызывается при каждой ротации QR, поэтому адреса считаем один раз.
    global _LOCAL_IPS_CACHE
    if _LOCAL_IPS_CACHE is None:
        _LOCAL_IPS_CACHE = local_ips()
    return _LOCAL_IPS_CACHE


APP_VERSION_RE = re.compile(r"[A-Za-z0-9._-]{1,32}")
DIAG_MAX_MS = 600_000


def clamp_int(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return low
    return max(low, min(high, int(value)))


def now_ms():
    return int(time.time() * 1000)


def local_ips():
    out = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            out.append(s.getsockname()[0])
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in out:
                out.append(ip)
    except Exception:
        pass
    return out


def shuffle(arr):
    a = list(arr)
    random.shuffle(a)
    return a


# ================================================================ игровой движок
class Game:
    def __init__(self, owner_id=None, room_id=""):
        self.owner_id = owner_id
        self.room_id = room_id
        self._snapshot_file = db.DATA_DIR / (
            f"room-{room_id}.json" if room_id else "session-state.json"
        )
        self.lock = asyncio.Lock()
        self.current_stream = config.get("stream", 1)
        self.session = {"id": None, "status": "lobby", "test": False}
        self.students = {}  # ws -> student
        self.by_nick = {}  # nick -> student
        self.teachers = set()
        self.order = []
        self.round = -1
        self.round_deadline = 0
        self.round_perm = None
        self.round_answered = set()
        self.intermission = False
        # Момент (мс) входа в межраундовую паузу — для сторожа зависшей паузы.
        self.intermission_since = 0
        self.paused = False
        self.pause_remain = 0
        self.qr_svg = None
        self.join_url = None
        self._timer = None
        self._reveal = None
        # Отложенная перепроверка «все ответили» после окна ожидания переподключения.
        self._grace = None
        # Фоновые задачи закрытия сокетов (держим ссылки, чтобы их не собрал GC).
        self._closers = set()
        # QR-картинка тяжёлая (PNG base64); шлём её учителю только при изменении.
        self.qr_version = 0
        self._teacher_qr_seen = {}
        # Последний записанный снимок — чтобы не переписывать файл без изменений.
        self._last_snapshot_key = None
        # Экран преподавателя обновляем «пачками»: на залпе ответов ставим этот
        # флаг, а фоновый цикл рассылает тяжёлое состояние не чаще раза в окно.
        self._teacher_dirty = False
        self.pending_imports = {}
        self.custom_specs = []
        self.load_custom_tasks()

    def time_limit_for(self, task):
        seconds = self.session.get("timeLimits", {}).get(task["type"]) if task else None
        return seconds * 1000 if seconds is not None else time_limit_for(task)

    @property
    def snapshot_file(self):
        return self._snapshot_file if self.room_id else SNAPSHOT_FILE

    # ---------- пользовательские задачи ----------
    def load_custom_tasks(self):
        try:
            self.custom_specs = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
            if not isinstance(self.custom_specs, list):
                self.custom_specs = []
        except Exception:
            self.custom_specs = []
        for spec in self.custom_specs:
            t = bank.build_custom_task(spec)
            if t and t["id"] not in bank.BY_ID:
                bank.TASKS.append(t)
                bank.BY_ID[t["id"]] = t

    def save_custom_tasks(self):
        try:
            CUSTOM_FILE.parent.mkdir(parents=True, exist_ok=True)
            CUSTOM_FILE.write_text(
                json.dumps(self.custom_specs, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as e:
            print("Не удалось сохранить пользовательские задачи:", e)

    # ---------- снимок состояния сессии (анти-краш) ----------
    def _is_active(self):
        # Сессию стоит хранить, пока есть участники или идёт игра. Пустое лобби
        # (после reset) — хранить нечего, снимок удаляем.
        return bool(self.room_id) or self.session["status"] == "running" or bool(self.by_nick)

    def snapshot_dict(self):
        # Только сериализуемые поля: без ws-сокетов, таймеров и asyncio-объектов.
        # by_nick/order восстанавливают очки, ответы и сам набор задач (с учётом
        # параметризации), round_* — текущий вопрос и дедлайн.
        return {
            "v": 1,
            "savedAt": int(time.time() * 1000),
            "current_stream": self.current_stream,
            "session": self.session,
            "by_nick": self.by_nick,
            "order": self.order,
            "round": self.round,
            "round_deadline": self.round_deadline,
            "round_perm": self.round_perm,
            "round_answered": list(self.round_answered),
            "intermission": self.intermission,
            "paused": self.paused,
            "pause_remain": self.pause_remain,
            "pending_imports": self.pending_imports,
        }

    def save_snapshot(self):
        # Пишем атомарно (temp + replace), чтобы краш в момент записи не оставил
        # битый файл. Любая ошибка не должна ронять игру — молча пропускаем.
        try:
            if not self._is_active():
                self.snapshot_file.unlink(missing_ok=True)
                return
            data = self.snapshot_dict()
            data.pop("savedAt", None)
            key = json.dumps(data, ensure_ascii=False)
            if key == self._last_snapshot_key and self.snapshot_file.exists():
                return  # ничего не изменилось — не пишем на диск каждые 2 с
            data["savedAt"] = now_ms()
            self.snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.snapshot_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.snapshot_file)
            self._last_snapshot_key = key
        except Exception as e:
            print("Не удалось сохранить снимок сессии:", e)

    def load_snapshot(self):
        # Восстанавливаем состояние из снимка при старте процесса. Возвращаем True,
        # если восстановлена идущая игра (нужно досоздать таймер раунда в lifespan).
        try:
            self._last_snapshot_key = None
            if not self.snapshot_file.exists():
                return False
            data = json.loads(self.snapshot_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("v") != 1:
                return False
            self.current_stream = data.get("current_stream", self.current_stream)
            self.session = data.get("session") or {"id": None, "status": "lobby", "test": False}
            # JSON приводит целочисленные ключи answers к строкам — возвращаем int.
            by_nick = {}
            restored_at = now_ms()
            for nick, s in (data.get("by_nick") or {}).items():
                ans = s.get("answers") or {}
                s["answers"] = {int(k): v for k, v in ans.items()}
                # После рестарта сервера все студенты отключены и сейчас
                # переподключаются. Без этого первый вернувшийся и ответивший
                # студент закрыл бы раунд за весь класс («все подключённые ответили»).
                s["disconnectedAt"] = restored_at
                by_nick[nick] = s
            self.by_nick = by_nick
            if self.session.get("status") == "running":
                # A restart is the one cause we genuinely know; students are mid-outage.
                for s in by_nick.values():
                    self.open_outage(s, cause="server_restart")
            self.order = data.get("order") or []
            self.round = data.get("round", -1)
            self.round_deadline = data.get("round_deadline", 0)
            self.round_perm = data.get("round_perm")
            self.round_answered = set(data.get("round_answered") or [])
            self.intermission = bool(data.get("intermission"))
            self.paused = bool(data.get("paused"))
            self.pause_remain = data.get("pause_remain", 0)
            self.pending_imports = data.get("pending_imports", {})
            n = len(self.by_nick)
            print(f"  Восстановлена сессия: статус={self.session['status']}, участников={n}")
            return self.session["status"] == "running"
        except Exception as e:
            print("Не удалось восстановить снимок сессии:", e)
            return False

    async def reschedule_after_restore(self):
        # После восстановления идущей игры досоздаём таймер раунда с учётом уже
        # прошедшего времени. На паузе таймера нет (его вернёт resume).
        async with self.lock:
            if (
                self.session["status"] != "running"
                or self.round < 0
                or self.round >= len(self.order)
            ):
                return
            if self.paused:
                return
            if self.intermission:
                self.intermission_since = int(time.time() * 1000)
                self._schedule("_reveal", REVEAL_MS, self._advance)
                return
            remain = self.round_deadline - int(time.time() * 1000)
            self._schedule("_timer", max(0, remain) + 400, lambda: self.end_round("timeout"))

    def available_tasks(self):
        if self.owner_id:
            u = accounts.user(self.owner_id)
            return accounts.catalog_tasks(u) if u and u["active"] else []
        return bank.active_tasks(config.get("activeTasks"))

    # ---------- отбор задач ----------
    def select_tasks(self):
        demo = config.get("demo") or {}
        pool = self.available_tasks()
        if not demo.get("enabled"):
            return list(pool)
        n = max(1, demo.get("count", 5))
        if len(pool) <= n:
            return shuffle(pool)
        picked = []
        if demo.get("onePerType"):
            for tp in dict.fromkeys(t["type"] for t in pool):
                sub = shuffle([t for t in pool if t["type"] == tp])
                if sub:
                    picked.append(sub[0])
        rest = shuffle([t for t in pool if t not in picked])
        for t in rest:
            if len(picked) >= n:
                break
            picked.append(t)
        return shuffle(picked)[:n]

    # ---------- QR ----------
    def build_qr(self):
        if PUBLIC_URL:
            base = PUBLIC_URL + "/"
        else:
            ips = cached_local_ips()
            ip = HOST_IP or (ips[0] if ips else "localhost")
            base = f"http://{ip}:{PORT}/"
        if self.room_id:
            base += "?room=" + self.room_id
        self.join_url = (
            (base + ("&" if "?" in base else "?") + "t=" + sec.current_token())
            if config["qrRotation"].get("enabled")
            else base
        )
        try:
            import segno

            buf = io.BytesIO()
            # Растровый PNG, а не SVG: при масштабировании SVG на экране между
            # модулями появляются тонкие швы (анти-алиасинг) — QR выглядит
            # «порезанным» и не читается камерой. PNG с border=4 (тихая зона)
            # и крупным scale даёт чёткие чёрно-белые модули.
            segno.make(self.join_url, error="m").save(buf, kind="png", scale=12, border=4)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            self.qr_svg = (
                f'<img src="data:image/png;base64,{b64}" alt="QR" '
                'style="width:100%;height:100%;display:block;'
                'image-rendering:pixelated">'
            )
            self.qr_version += 1
        except Exception as e:
            print("[qr] segno недоступен — на экране будет только ссылка.", e)

    # ---------- рассылки ----------
    def log_connection(self, ws, event, **fields):
        self.log_connection_for(ws, self.students.get(ws), event, **fields)

    def log_connection_for(self, ws, student, event, **fields):
        scope = getattr(ws, "scope", {})
        record = {
            "event": event,
            "session_id": self.session["id"],
            "connection_id": scope.get("connection_id", "unknown"),
            **fields,
        }
        if student:
            # Correlate reconnects within a session without exposing names or IPs.
            record["participant"] = hashlib.sha256(
                f"{self.session['id']}:{student['nick']}".encode()
            ).hexdigest()[:16]
        connection_log.info("connection %s", json.dumps(record, ensure_ascii=False))

    async def send(self, ws, msg):
        # Таймаут обязателен: без него один «залипший» сокет (телефон с плохим
        # Wi-Fi, забитый TCP-буфер) блокирует отправку под общим game.lock и
        # подвешивает весь раунд для остальных. 5с — отваливаем медленного.
        if (
            ws not in self.teachers
            and self.session.get("reveal", "immediate") != "immediate"
            and msg.get("type") in ("answered", "roundover")
        ):
            msg = {
                k: v
                for k, v in msg.items()
                if k
                not in ("correct", "points", "basePoints", "speedBonus", "streakBonus", "streak")
            }
            msg["feedbackHidden"] = True
        if msg.get("type") == "rejected" and ws not in self.teachers:
            self.log_connection(ws, "join_rejected", reason=msg.get("reason"))
        try:
            await asyncio.wait_for(ws.send_text(json.dumps(msg, ensure_ascii=False)), timeout=5)
        except Exception as exc:
            self.log_connection(ws, "send_failed", error=type(exc).__name__)
            # Раньше здесь только писали в лог, а сокет оставался «живым»:
            # студент не получал, например, новый вопрос, но продолжал получать
            # pong и поэтому не переподключался — сидел на старом экране весь
            # раунд. Теперь такое соединение выбрасываем: клиент заметит
            # отсутствие pong, переподключится и получит актуальное состояние.
            if ws not in self.teachers:
                self.drop_student_socket(ws, "send_failed")

    def _mark_left(self, s, ws=None, cause=None):
        # Студент остался без единого живого сокета — запоминаем момент, чтобы
        # несколько секунд не закрывать раунд без него (см. maybe_end_round).
        if not any(st is s for st in self.students.values()):
            s["disconnectedAt"] = now_ms()
            if cause != "replaced":
                self.open_outage(s, ws, cause)

    def diagnostics_enabled(self):
        return bool(self.session.get("id")) and not self.session.get("test")

    def open_outage(self, s, ws=None, cause=None, close_code=None):
        """Record the start of an outage. Only observed facts are stored; no cause = unknown."""
        if not self.diagnostics_enabled() or self.session["status"] != "running" or s.get("kicked"):
            return
        scope = getattr(ws, "scope", None)
        if close_code is None and isinstance(scope, dict):
            close_code = scope.get("close_code")
        if cause is None and isinstance(close_code, int):
            cause = "closed"
        self.flush_diag(s)
        db.open_connection_interval(self.session["id"], s["nick"], cause, close_code)

    def flush_diag(self, s):
        diag = s.get("diag")
        if diag and self.diagnostics_enabled():
            db.save_connection_stats(self.session["id"], s["nick"], diag)

    @staticmethod
    def diag_of(s):
        return s.setdefault(
            "diag",
            {
                "version": None,
                "hbN": 0,
                "hbSum": 0,
                "hbMax": 0,
                "ackN": 0,
                "ackSum": 0,
                "ackMax": 0,
                "redelivered": 0,
            },
        )

    def note_client_diag(self, s, raw):
        """Merge bounded latency aggregates reported by the client ping (never trusted blindly)."""
        if not isinstance(raw, dict):
            return
        diag = self.diag_of(s)
        for prefix in ("hb", "ack"):
            n = clamp_int(raw.get(prefix + "N"), 0, 200)
            if not n:
                continue
            diag[prefix + "N"] += n
            diag[prefix + "Sum"] += clamp_int(raw.get(prefix + "Sum"), 0, 200 * DIAG_MAX_MS)
            diag[prefix + "Max"] = max(
                diag[prefix + "Max"], clamp_int(raw.get(prefix + "Max"), 0, DIAG_MAX_MS)
            )

    def drop_student_socket(self, ws, reason, notice=None):
        # Отцепляем сокет от игры немедленно (рассылки и подсчёт «онлайн» его
        # больше не видят) и закрываем в фоне: закрытие «мёртвого» сокета само
        # может зависнуть, а мы, как правило, держим game.lock.
        scope = getattr(ws, "scope", None)
        if isinstance(scope, dict):
            if scope.get("algoclimb_dropped"):
                return
            scope["algoclimb_dropped"] = True
        s = self.students.pop(ws, None)
        if s is not None:
            self.log_connection_for(ws, s, "dropped", reason=reason)
            self._mark_left(s, ws, reason if reason in (*db.CONN_CAUSES, "replaced") else None)
            self.mark_teacher_dirty()
        if not hasattr(ws, "close"):
            return

        async def close_quietly():
            try:
                if notice is not None:
                    await asyncio.wait_for(
                        ws.send_text(json.dumps(notice, ensure_ascii=False)), timeout=1
                    )
            except Exception:
                pass
            try:
                await asyncio.wait_for(ws.close(code=4000), timeout=2)
            except Exception:
                pass

        task = asyncio.create_task(close_quietly())
        self._closers.add(task)
        task.add_done_callback(self._closers.discard)

    def reap_stale(self):
        # Сокеты, молчащие дольше STALE_AFTER_S (клиент шлёт ping каждые ~4 с).
        now = time.monotonic()
        for ws in list(self.students):
            scope = getattr(ws, "scope", None)
            last = scope.get("last_rx") if isinstance(scope, dict) else None
            if last is not None and now - last > STALE_AFTER_S:
                self.drop_student_socket(ws, "stale")

    async def broadcast_students(self, make_msg):
        # Рассылка всем студентам ПАРАЛЛЕЛЬНО, а не по очереди, чтобы медленный
        # клиент не тормозил доставку остальным. make_msg(s) -> dict | None.
        targets = [(ws, s) for ws, s in list(self.students.items()) if not s["kicked"]]
        coros = []
        for ws, s in targets:
            msg = make_msg(s)
            if msg is not None:
                coros.append(self.send(ws, msg))
        if coros:
            await asyncio.gather(*coros)

    def find_participant(self, nick):
        s = self.by_nick.get(nick)
        if s is not None:
            return s
        folded = nick.casefold()
        return next((v for k, v in self.by_nick.items() if k.casefold() == folded), None)

    def connected_nicks(self):
        return {s["nick"] for s in self.students.values() if not s["kicked"]}

    def is_connected(self, nick):
        return any(s["nick"] == nick for s in self.students.values())

    def roster_arr(self):
        return [
            {"nick": s["nick"], "icon": s["icon"], "connected": self.is_connected(s["nick"])}
            for s in self.by_nick.values()
            if not s["kicked"]
        ]

    def leaderboard(self, include_answers=True):
        rows = []
        for s in self.by_nick.values():
            if s["kicked"]:
                continue
            answers = (
                [
                    ({"correct": a["correct"], "answered": a["answered"]} if a else None)
                    for a in (s["answers"].get(i) for i in range(len(self.order)))
                ]
                if include_answers
                else []
            )
            rows.append(
                {
                    "nick": s["nick"],
                    "icon": s["icon"],
                    "score": s["score"],
                    "correct": s["correct"],
                    "tabLeaves": s["tabLeaves"],
                    "fastAnswers": s.get("fastAnswers", 0),
                    "connected": self.is_connected(s["nick"]),
                    "answeredThisRound": s["nick"] in self.round_answered,
                    "answers": answers,
                }
            )
        rows.sort(key=lambda r: (-r["score"], -r["correct"]))
        for i, r in enumerate(rows):
            r["rank"] = i + 1
        return rows

    def answer_key_data(self):
        pool = self.available_tasks()
        return [
            {
                "id": t["id"],
                "title": t["title"],
                "prompt": t["prompt"],
                "topic": t.get("topic"),
                "type": t["type"],
                "level": t.get("level", 1),
                "answer": bank.answer_text(t),
            }
            for t in pool
        ]

    def session_details(self):
        out = []
        for ri, task in enumerate(self.order):
            responses = []
            for s in self.by_nick.values():
                if s["kicked"]:
                    continue
                a = s["answers"].get(ri)
                responses.append(
                    {
                        "nick": s["nick"],
                        "icon": s["icon"],
                        "answered": bool(a and a["answered"]),
                        "correct": bool(a and a["correct"]),
                        "ms": (a["ms"] if (a and a["answered"]) else None),
                        "points": (a["points"] if a else 0),
                        "answer": (a.get("ansText", "") if (a and a["answered"]) else None),
                    }
                )
            is_gr = task["type"] in ("graph", "order")
            out.append(
                {
                    "index": ri,
                    "id": task["id"],
                    "title": task["title"],
                    "prompt": task["prompt"],
                    "type": task["type"],
                    "figure": task.get("figure"),
                    "correctAnswer": bank.answer_text(task),
                    "nodes": (task.get("nodes") or []) if is_gr else None,
                    "answerGraph": bank.answer_edges(task) if is_gr else None,
                    "responses": responses,
                }
            )
        return out

    async def broadcast_teacher(self):
        task = self.order[self.round] if self.round >= 0 else None
        running = self.session["status"] == "running"
        payload = {
            "type": "state",
            "session": {
                "status": self.session["status"],
                "stream": self.current_stream,
                "total": len(self.order),
                "metadata": self.session.get("metadata"),
                "preparation": self.session.get("preparation"),
                "reveal": self.session.get("reveal", "after"),
                "attendanceSettings": {
                    "enabled": bool(self.session.get("geo")),
                    "radius": (self.session.get("geo") or {}).get("radius", 200),
                },
            },
            "test": bool(self.session["test"]),
            "gradesExportEnabled": bool(config["gsheets"].get("enabled")),
            "round": self.round,
            "roundTotal": len(self.order),
            "currentType": task["type"] if task else None,
            "currentId": task["id"] if task else None,
            "currentTitle": task["title"] if task else None,
            "currentPrompt": task["prompt"] if task else None,
            # Варианты в том порядке, в каком их видят студенты в этом раунде.
            "currentOptions": [task["options"][i] for i in self.round_perm]
            if task and task["type"] == "choice" and self.round_perm
            else None,
            "currentAnswer": bank.answer_text(task) if task else None,
            "deadline": self.round_deadline
            if (running and not self.intermission and not self.paused)
            else 0,
            # На паузе deadline не идёт: пульту нужен замороженный остаток.
            "pauseRemaining": self.pause_remain if (running and self.paused) else 0,
            "limit": self.time_limit_for(task) if task else 0,
            "serverTime": int(time.time() * 1000),
            "answeredCount": len(self.round_answered),
            "activeCount": len(self.connected_nicks()),
            "intermission": self.intermission,
            "paused": self.paused,
            "token": sec.current_token() if config["qrRotation"].get("enabled") else None,
            "joinUrl": self.join_url,
            "roster": self.roster_arr(),
            "room": self.room_id,
            "attendance": db._all(
                "SELECT nick,status,distance,accuracy FROM attendance_checks WHERE room=?",
                (self.room_id,),
            )
            if self.room_id
            else [],
            # The live UI needs totals, not every student's per-question history.
            # Send the full breakdown once the session finishes.
            "leaderboard": self.leaderboard(include_answers=not running),
            "details": self.session_details() if self.order and not running else [],
        }
        # Любая полная рассылка гасит отложенный флаг — повтор не нужен.
        self._teacher_dirty = False
        for ws in list(self.teachers):
            if self.owner_id:
                try:
                    accounts.current(ws)
                except Exception:
                    self.teachers.discard(ws)
                    await ws.close(code=1008)
                    continue
            # PNG-картинку QR (несколько КБ) отправляем, только если этот
            # экран её ещё не видел: раньше она уходила с каждым обновлением
            # (до ~3 раз в секунду во время залпа ответов).
            if self._teacher_qr_seen.get(ws) != self.qr_version:
                self._teacher_qr_seen[ws] = self.qr_version
                await self.send(ws, {**payload, "qrSvg": self.qr_svg})
            else:
                await self.send(ws, payload)

    def mark_teacher_dirty(self):
        # Отложенная рассылка преподавателю: собственно отправку сделает
        # teacher_flush_loop в пределах окна. Дёшево и схлопывает залпы ответов.
        self._teacher_dirty = True

    async def send_current_task(self, s, ws):
        if self.round < 0 or not self.order[self.round]:
            return
        task = self.order[self.round]
        pub = bank.public_task(task)
        if task["type"] == "choice" and self.round_perm:
            pub["options"] = [task["options"][i] for i in self.round_perm]
        await self.send(
            ws,
            {
                "type": "task",
                "index": self.round,
                "total": len(self.order),
                "task": pub,
                "deadline": self.round_deadline,
                "serverTime": int(time.time() * 1000),
                "limit": self.time_limit_for(task),
            },
        )
        a = s["answers"].get(self.round)
        if a and a["answered"]:
            await self.send(
                ws,
                {
                    "type": "answered",
                    "correct": a["correct"],
                    "points": a["points"],
                    "picked": a.get("picked"),
                },
            )
        if self.paused:
            await self.send(ws, {"type": "paused"})

    # ---------- таймеры ----------
    def _cancel_timers(self):
        for t in (self._timer, self._reveal, self._grace):
            if t:
                t.cancel()
        self._timer = None
        self._reveal = None
        self._grace = None

    def _schedule(self, attr, delay_ms, coro_factory):
        previous = getattr(self, attr)
        if previous and previous is not asyncio.current_task():
            previous.cancel()

        async def run():
            try:
                await asyncio.sleep(delay_ms / 1000)
            except asyncio.CancelledError:
                return
            async with self.lock:
                # The callback may cancel or replace timers. Detach this task
                # first so end_round/finish_game cannot cancel their own caller.
                if getattr(self, attr) is not asyncio.current_task():
                    return
                setattr(self, attr, None)
                await coro_factory()

        task = asyncio.create_task(run())
        setattr(self, attr, task)

    # ---------- игровой цикл ----------
    async def begin_round(self, idx):
        self.round = idx
        task = self.order[idx]
        self.intermission = False
        self.intermission_since = 0
        print(f"[round] begin {idx + 1}/{len(self.order)} id={task['id']} type={task['type']}")
        self.round_answered = set()
        self.round_perm = (
            shuffle(list(range(len(task["options"])))) if task["type"] == "choice" else None
        )
        self.round_deadline = int(time.time() * 1000) + self.time_limit_for(task)
        self.paused = False
        self.pause_remain = 0
        await asyncio.gather(
            *(
                self.send_current_task(s, ws)
                for ws, s in list(self.students.items())
                if not s["kicked"]
            )
        )
        if self._timer:
            self._timer.cancel()
        self._schedule("_timer", self.time_limit_for(task) + 400, lambda: self.end_round("timeout"))
        await self.broadcast_teacher()

    async def end_round(self, reason):
        if self.round < 0 or self.intermission:
            return
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._grace:
            self._grace.cancel()
            self._grace = None
        for s in self.by_nick.values():
            if s["kicked"]:
                continue
            a = s["answers"].get(self.round)
            if not a or not a["answered"]:
                s["answers"][self.round] = {
                    "taskId": self.order[self.round]["id"],
                    "correct": False,
                    "points": 0,
                    "answered": False,
                }
                s["streak"] = 0
        self.intermission = True
        self.intermission_since = int(time.time() * 1000)
        print(f"[round] end {self.round + 1}/{len(self.order)} reason={reason}")

        def _roundover(s):
            a = s["answers"].get(self.round)
            return {
                "type": "roundover",
                "correct": bool(a and a["correct"]),
                "answered": bool(a and a["answered"]),
            }

        await self.broadcast_students(_roundover)
        await self.broadcast_teacher()
        self._schedule("_reveal", REVEAL_MS, self._advance)

    async def _advance(self):
        self.intermission = False
        self.intermission_since = 0
        if self.round + 1 >= len(self.order):
            await self.finish_game()
        else:
            await self.begin_round(self.round + 1)

    # Сторож зависшей межраундовой паузы. В норме end_round планирует _reveal,
    # который через REVEAL_MS вызывает _advance и запускает следующий раунд. Если
    # эта задача по какой-то причине не сработала (отменена, потеряна, не
    # дождалась lock) — игра навсегда остаётся в intermission: таймер показывает
    # «—», а Пропустить/Пауза/+время не действуют (они по дизайну выключены на
    # паузе). Здесь мы замечаем, что пауза длится заметно дольше положенного, и
    # до-толкаем игру сами. Вызывается из фонового цикла уже под game.lock.
    async def watchdog_tick(self):
        if self.session["status"] != "running" or not self.intermission:
            return
        if self.round < 0 or not self.intermission_since:
            return
        stuck_ms = int(time.time() * 1000) - self.intermission_since
        if stuck_ms < REVEAL_MS + 5000:
            return
        if self._reveal and not self._reveal.done():
            return  # запланированный переход ещё жив — не вмешиваемся
        print(f"[watchdog] зависшая пауза {stuck_ms} мс — принудительный переход дальше")
        await self._advance()

    async def maybe_end_round(self):
        if (
            self.paused
            or self.session["status"] != "running"
            or self.round < 0
            or self.intermission
        ):
            return
        connected = self.connected_nicks()
        if not connected or not all(n in self.round_answered for n in connected):
            return
        # Все подключённые ответили. Но если у кого-то связь оборвалась только
        # что, он, скорее всего, уже переподключается — даём ему несколько
        # секунд, а не закрываем раунд без него.
        now = now_ms()
        wait_ms = 0
        for s in self.by_nick.values():
            if s["kicked"] or s["nick"] in connected or s["nick"] in self.round_answered:
                continue
            left = RECONNECT_GRACE_MS - (now - s.get("disconnectedAt", 0))
            if left > 0:
                wait_ms = max(wait_ms, left)
        if wait_ms > 0:
            self._schedule("_grace", wait_ms + 50, self.maybe_end_round)
            return
        await self.end_round("all")

    # ---------- управление раундом ----------
    async def pause_round(self):
        if (
            self.session["status"] != "running"
            or self.round < 0
            or self.intermission
            or self.paused
        ):
            return
        self.paused = True
        self.pause_remain = max(0, self.round_deadline - int(time.time() * 1000))
        if self._timer:
            self._timer.cancel()
            self._timer = None
        await self.broadcast_students(lambda s: {"type": "paused"})
        await self.broadcast_teacher()

    async def resume_round(self):
        if (
            self.session["status"] != "running"
            or self.round < 0
            or self.intermission
            or not self.paused
        ):
            return
        self.paused = False
        self.round_deadline = int(time.time() * 1000) + self.pause_remain
        self._schedule("_timer", self.pause_remain + 400, lambda: self.end_round("timeout"))
        await self.broadcast_students(
            lambda s: {
                "type": "resumed",
                "deadline": self.round_deadline,
                "serverTime": int(time.time() * 1000),
                "limit": self.time_limit_for(self.order[self.round]),
            }
        )
        await self.broadcast_teacher()
        # Пока шла пауза, могло истечь окно ожидания переподключившихся.
        await self.maybe_end_round()

    async def skip_round(self):
        if self.session["status"] != "running" or self.round < 0:
            return
        # Если мы уже в межраундовой паузе, «Пропустить» означает «не жди
        # разбор — сразу следующий вопрос». Это же аварийный выход, если пауза
        # зависла (запланированный переход не сработал): до-толкаем игру вручную.
        if self.intermission:
            if self._reveal:
                self._reveal.cancel()
                self._reveal = None
            await self._advance()
            return
        self.paused = False
        if self._timer:
            self._timer.cancel()
            self._timer = None
        await self.end_round("skip")

    async def add_round_time(self, ms):
        if self.session["status"] != "running" or self.round < 0 or self.intermission:
            return
        ms = max(0, min(120000, int(ms)))
        if self.paused:
            self.pause_remain += ms
            await self.broadcast_teacher()
            return
        self.round_deadline += ms
        self._schedule(
            "_timer",
            max(0, self.round_deadline - int(time.time() * 1000)) + 400,
            lambda: self.end_round("timeout"),
        )
        for ws, s in list(self.students.items()):
            if s["kicked"]:
                continue
            await self.send(
                ws,
                {
                    "type": "addtime",
                    "deadline": self.round_deadline,
                    "serverTime": int(time.time() * 1000),
                },
            )
        await self.broadcast_teacher()

    async def finish_game(self):
        ranked = self.leaderboard()
        if not self.session["test"]:
            for s in self.by_nick.values():
                self.flush_diag(s)
            db.finish_session(self.session["id"], ranked)
        self.session["status"] = "finished"
        self.session["finishedAt"] = int(time.time())
        if self.owner_id:
            u = accounts.user(self.owner_id)
            if (
                u
                and u["suspend_after"]
                and not any(
                    g is not self
                    and g.owner_id == self.owner_id
                    and g.session["status"] == "running"
                    for g in rooms.values()
                )
            ):
                db._exec("UPDATE users SET active=0,suspend_after=0 WHERE id=?", (self.owner_id,))
                accounts.revoke_all(self.owner_id)

        await self.broadcast_students(lambda s: self.session_end_payload(s, ranked))
        await self.broadcast_teacher()

    def session_end_payload(self, s, ranked=None):
        if ranked is None:
            ranked = self.leaderboard()
        place = next((i + 1 for i, r in enumerate(ranked) if r["nick"] == s["nick"]), 0)
        review = []
        for ri, task in enumerate(self.order) if self.session.get("reveal") != "teacher" else []:
            a = s["answers"].get(ri)
            review.append(
                {
                    "title": task["title"],
                    "prompt": task["prompt"],
                    "type": task["type"],
                    "answered": bool(a and a["answered"]),
                    "correct": bool(a and a["correct"]),
                    "yourAnswer": (a.get("ansText", "") if (a and a["answered"]) else None),
                    "correctAnswer": bank.answer_text(task),
                    "explain": EXPLAIN.get(task["id"], ""),
                }
            )
        return {
            "type": "sessionend",
            "place": place,
            "score": s["score"],
            "correct": s["correct"],
            "total": len(self.order),
            "bestStreak": s.get("bestStreak", 0),
            "review": review,
        }

    # ---------- обработка сообщений студента ----------
    async def handle_student(self, ws, msg, ip):
        if msg.get("type") == "join":
            if not isinstance(msg.get("nick"), str) or (
                msg.get("icon") is not None and not isinstance(msg["icon"], str)
            ):
                return await self.send(
                    ws, {"type": "rejected", "reason": "Please enter a valid nickname and icon."}
                )
            nick = (msg.get("nick") or "").strip()
            if len(nick) > 96:
                return await self.send(
                    ws, {"type": "rejected", "reason": "Use a nickname of 96 characters or fewer."}
                )
            if not nick:
                return await self.send(ws, {"type": "rejected", "reason": "Enter your nickname."})
            dbg = config["debug"].get("enabled") and is_loopback(ip)
            existing = self.find_participant(nick)
            if existing is not None:
                nick = existing["nick"]  # «ivan» и «Ivan» — один и тот же участник
            is_reconnect = existing is not None and not existing["kicked"]
            # A shared admission QR proves classroom access, not nickname ownership.
            # Old pages cannot retain resume secrets; keep their compatibility
            # status for this session until a capable client upgrades the entry.
            resume = msg.get("resume")
            resume_ok = bool(
                is_reconnect
                and existing.get("resume")
                and isinstance(resume, str)
                and secrets.compare_digest(existing["resume"].encode(), resume.encode())
            )
            legacy = is_reconnect and (
                existing.get("legacyResume", False) or not existing.get("resume")
            )
            if msg.get("auto") and not (resume_ok or legacy):
                # Автовосход после перезагрузки страницы: восстановить нечего
                # (новое занятие, сброс, кик). Клиент молча покажет форму входа.
                return await self.send(
                    ws,
                    {
                        "type": "rejected",
                        "code": "resume_failed",
                        "reason": "Your previous session could not be restored. Join again.",
                    },
                )
            if is_reconnect and not (resume_ok or legacy):
                return await self.send(
                    ws,
                    {
                        "type": "rejected",
                        "code": "resume_required",
                        "reason": "This nickname is already in use. Return using your original browser.",
                    },
                )
            if not dbg and not (resume_ok or legacy):
                if not sec.token_ok(msg.get("token")):
                    return await self.send(
                        ws,
                        {
                            "type": "rejected",
                            "reason": "Invalid or expired code. Scan the current QR code.",
                        },
                    )
                if config["qrRotation"].get("enabled") and not sec.consume_nonce(msg.get("nonce")):
                    return await self.send(
                        ws,
                        {
                            "type": "rejected",
                            "reason": "Your sign-in session expired. Refresh the page and join again.",
                        },
                    )
            if existing:
                if existing["kicked"]:
                    return await self.send(
                        ws,
                        {"type": "rejected", "reason": "You have been removed from this session."},
                    )
                s = existing
                # Старые сокеты того же участника — либо «мёртвые» (телефон
                # сменил сеть, сервер ещё не заметил), либо вторая вкладка.
                # Отцепляем их, чтобы рассылки не ждали мёртвый сокет, а вторая
                # вкладка показала «открыто на другом устройстве» и не
                # переподключалась по кругу.
                for other, st in list(self.students.items()):
                    if st is s and other is not ws:
                        self.drop_student_socket(other, "replaced", notice={"type": "replaced"})
                self.students[ws] = s
            else:
                if self.session["status"] != "lobby":
                    return await self.send(
                        ws, {"type": "rejected", "reason": "The session has already started."}
                    )
                s = {
                    "nick": nick,
                    "icon": (msg.get("icon") or "👾")[:32],
                    "ip": ip,
                    "joinedAt": int(time.time() * 1000),
                    "score": 0,
                    "correct": 0,
                    "streak": 0,
                    "bestStreak": 0,
                    "tabLeaves": 0,
                    "fastAnswers": 0,
                    "kicked": False,
                    "answers": {},
                }
                self.by_nick[nick] = s
                self.students[ws] = s
            if legacy or not is_reconnect:
                s["legacyResume"] = msg.get("resumeProtocol") != 1
            if resume_ok and msg.get("resumeProtocol") == 1:
                s["legacyResume"] = False
            if not s.get("resume"):
                s["resume"] = secrets.token_urlsafe(18)
            s.pop("disconnectedAt", None)
            recovery = msg.get("recovery")
            if recovery not in (
                "initial",
                "heartbeat_timeout",
                "open_timeout",
                "socket_closed",
                "send_failed",
                "answer_timeout",
                "resume_probe",
                "page_reload",
            ):
                recovery = "unspecified"
            self.log_connection(ws, "reconnected" if is_reconnect else "joined", recovery=recovery)
            version = msg.get("appVersion")
            version = (
                version if isinstance(version, str) and APP_VERSION_RE.fullmatch(version) else None
            )
            diag = self.diag_of(s)
            if version:
                diag["version"] = version
            if self.session.get("id") and not self.session["test"]:
                db.record_event(
                    self.session["id"], s["nick"], "reconnected" if is_reconnect else "joined"
                )
                if is_reconnect and self.session["status"] == "running":
                    db.close_connection_interval(
                        self.session["id"],
                        s["nick"],
                        recovery if recovery != "unspecified" else None,
                        version,
                        clamp_int(msg.get("attempt"), 0, 1000),
                        clamp_int(msg.get("outageMs"), 0, 3_600_000),
                    )
            await self.send(
                ws,
                {
                    "type": "joined",
                    "nick": s["nick"],
                    "icon": s["icon"],
                    "status": self.session["status"],
                    # Секрет переподключения: только этому сокету, не учителю.
                    "resume": s["resume"],
                },
            )
            if self.session["status"] == "running":
                # Всегда возвращаем текущий вопрос (в т.ч. при переподключении),
                # чтобы вернувшийся студент не завис на экране лобби. Если идёт
                # пауза между вопросами — следом шлём roundover, чтобы показать
                # «итоги/следующий вопрос», а не живой таймер.
                await self.send_current_task(s, ws)
                if self.intermission:
                    await self.send(ws, {"type": "roundover"})
            elif self.session["status"] == "finished":
                await self.send(ws, self.session_end_payload(s))
            self.mark_teacher_dirty()
            return

        s = self.students.get(ws)
        if not s or s.get("kicked"):
            return

        if msg.get("type") == "answer":
            if self.session["status"] != "running" or self.round < 0 or self.intermission:
                return
            task = self.order[self.round]
            if not task or task["id"] != msg.get("taskId"):
                return
            if clamp_int(msg.get("attempt"), 0, 1000) > 1:
                # The client re-sent an unacknowledged answer after reconnecting.
                self.diag_of(s)["redelivered"] += 1
            if s["nick"] in self.round_answered:
                return
            now = int(time.time() * 1000)
            reason = "paused" if self.paused else "expired" if now >= self.round_deadline else None
            payload = msg.get("payload")
            if reason is None and not valid_answer(task, payload):
                reason = "invalid_payload"
            if reason:
                messages = {
                    "paused": "The question is paused. Try again after it resumes.",
                    "expired": "Time is up. This answer was not accepted.",
                    "invalid_payload": "Invalid answer format. Please try again.",
                }
                return await self.send(
                    ws,
                    {
                        "type": "answerRejected",
                        "taskId": task["id"],
                        "reason": reason,
                        "message": messages[reason],
                    },
                )
            picked = payload.get("choice") if task["type"] == "choice" else None
            if task["type"] == "choice" and self.round_perm and picked is not None:
                payload = {"choice": self.round_perm[picked]}
            correct = bool(bank.run_check(task, payload))
            self.round_answered.add(s["nick"])
            limit = self.time_limit_for(task)
            frac = max(0, min(1, (self.round_deadline - now) / limit))
            points = base_points = speed_bonus = streak_bonus = 0
            if correct:
                s["correct"] += 1
                s["streak"] = s.get("streak", 0) + 1
                if s["streak"] > s["bestStreak"]:
                    s["bestStreak"] = s["streak"]
                lvl = task.get("level", 1)
                base_points = round(SCORE["base"] * lvl * SCORE["minFraction"])
                speed_bonus = round(SCORE["base"] * lvl * (1 - SCORE["minFraction"]) * frac)
                step = SCORE.get("streakStep", 25)
                cap = SCORE.get("streakMax", 100)
                streak_bonus = min(cap, max(0, s["streak"] - 1) * step)
                points = base_points + speed_bonus + streak_bonus
                s["score"] += points
            else:
                s["streak"] = 0

            raw_payload = msg.get("payload") or {}
            ty = task["type"]
            if ty == "choice" and picked is not None:
                ans_text = task["options"][payload["choice"]]
            elif ty == "graph":
                ans_text = (
                    ", ".join(f"{e[0]}–{e[1]}" for e in (raw_payload.get("edges") or []))
                    or "(empty)"
                )
            elif ty == "order":
                ans_text = " → ".join(str(x) for x in (raw_payload.get("order") or [])) or "(empty)"
            elif ty == "sort":
                ans_text = "[" + ", ".join(str(x) for x in (raw_payload.get("array") or [])) + "]"
            elif ty == "blank":
                ans_text = (
                    " | ".join(
                        "∅" if (v == "" or v is None) else str(v)
                        for v in (raw_payload.get("blanks") or [])
                    )
                    or "(empty)"
                )
            else:
                ans_text = ""
            ans_ms = now - (self.round_deadline - limit)
            s["answers"][self.round] = {
                "taskId": task["id"],
                "correct": correct,
                "points": points,
                "answered": True,
                "picked": picked,
                "ansText": ans_text,
                "ms": ans_ms,
            }
            if not self.session["test"]:
                db.record_answer(self.session["id"], s["nick"], task["id"], correct, ans_ms)
                db._exec(
                    "UPDATE answers SET answer_text=?,points=?,payload_json=? WHERE id=(SELECT MAX(id) FROM answers WHERE session_id=? AND nick=?)",
                    (
                        ans_text,
                        points,
                        json.dumps(raw_payload, ensure_ascii=False),
                        self.session["id"],
                        s["nick"],
                    ),
                )

            if correct and 0 <= ans_ms < AC.get("fastMs", 1500):
                s["fastAnswers"] = s.get("fastAnswers", 0) + 1
                if not self.session["test"]:
                    db.record_event(self.session["id"], s["nick"], "fast")
                for t in list(self.teachers):
                    await self.send(
                        t,
                        {
                            "type": "flag",
                            "nick": s["nick"],
                            "kind": "fast",
                            "count": s["fastAnswers"],
                        },
                    )

            await self.send(
                ws,
                {
                    "type": "answered",
                    "correct": correct,
                    "points": points,
                    "basePoints": base_points,
                    "speedBonus": speed_bonus,
                    "streakBonus": streak_bonus,
                    "streak": s["streak"],
                    "picked": picked,
                },
            )
            # Горячий путь: на залпе из 100+ ответов НЕ шлём тяжёлое состояние
            # на каждый ответ (leaderboard+details — O(студенты×раунды)), а
            # помечаем экран «грязным». Если раунд закрылся (все ответили) —
            # end_round разошлёт финальное состояние сразу.
            self.mark_teacher_dirty()
            await self.maybe_end_round()
            return

        if msg.get("type") == "tableave":
            s["tabLeaves"] += 1
            if not self.session["test"]:
                db.record_event(self.session["id"], s["nick"], "tableave")
            for t in list(self.teachers):
                await self.send(
                    t,
                    {
                        "type": "flag",
                        "nick": s["nick"],
                        "kind": "tableave",
                        "count": s["tabLeaves"],
                    },
                )
            # Раньше — полная немедленная рассылка состояния на каждый уход со
            # вкладки (в обход 300-мс пачек). Класс разом свернул браузер = залп
            # тяжёлых рассылок под общим lock.
            self.mark_teacher_dirty()

    async def on_student_disconnect(self, ws):
        s = self.students.pop(ws, None)
        if s is not None:
            if self.session.get("id") and not self.session["test"]:
                db.record_event(self.session["id"], s["nick"], "disconnected")
            self._mark_left(s, ws, getattr(ws, "scope", {}).get("close_cause"))
            if self.session["status"] == "running" and not self.intermission:
                # Если остальные уже ответили, раунд закроется после окна ожидания.
                await self.maybe_end_round()
        self.mark_teacher_dirty()

    # ---------- статистика (вне game.lock и вне event loop) ----------
    # Раньше getStats выполнялся под общим game.lock прямо в event loop.
    # list_sessions делает подзапросы по всей истории ответов без индексов, так
    # что открытая во время пары «Статистика» подвешивала весь класс (pong не
    # уходили → у студентов срабатывал таймаут heartbeat). Состояние игры эти
    # запросы не трогают, поэтому lock не нужен; чтение идёт через отдельное
    # соединение SQLite (WAL: читатель не блокирует запись ответов).
    async def handle_teacher_db(self, ws, msg):
        t = msg.get("type")
        if t == "getStats":
            try:
                stats = await asyncio.to_thread(stats_data, msg.get("stream"), AC)
                await self.send(ws, {"type": "stats", **stats})
            except Exception as e:
                await self.send(
                    ws,
                    {
                        "type": "stats",
                        "sessions": [],
                        "tasks": [],
                        "backend": db.backend,
                        "error": str(e),
                    },
                )
            return True
        if t == "wipeData":
            try:
                await asyncio.to_thread(db.wipe_all)
                await self.send(ws, {"type": "wiped", "ok": True})
                stats = await asyncio.to_thread(stats_data, None, AC)
                await self.send(ws, {"type": "stats", **stats})
            except Exception as e:
                await self.send(ws, {"type": "wiped", "ok": False, "error": str(e)})
            return True
        return False

    # ---------- обработка сообщений преподавателя ----------
    async def handle_teacher(self, ws, msg):
        t = msg.get("type")
        if t == "addTask":
            task = bank.build_custom_task(msg.get("task"))
            if not task:
                return await self.send(
                    ws,
                    {
                        "type": "taskAdded",
                        "ok": False,
                        "error": "Invalid question. Check the required fields.",
                    },
                )
            if task["id"] in bank.BY_ID:
                return await self.send(
                    ws,
                    {
                        "type": "taskAdded",
                        "ok": False,
                        "error": "A question with this ID already exists.",
                    },
                )
            bank.TASKS.append(task)
            bank.BY_ID[task["id"]] = task
            self.custom_specs.append({**msg["task"], "id": task["id"]})
            self.save_custom_tasks()
            for w in list(self.teachers):
                await self.send(w, {"type": "catalog", "items": bank.catalog_data()})
                await self.send(w, {"type": "answerkey", "items": self.answer_key_data()})
            return await self.send(
                ws, {"type": "taskAdded", "ok": True, "id": task["id"], "title": task["title"]}
            )
        if t == "deleteTask" and msg.get("id"):
            tid = msg["id"]
            found = bank.BY_ID.get(tid)
            if not found or not found.get("custom"):
                return await self.send(
                    ws,
                    {
                        "type": "taskAdded",
                        "ok": False,
                        "error": "Only custom questions can be deleted.",
                    },
                )
            bank.TASKS[:] = [x for x in bank.TASKS if x["id"] != tid]
            bank.BY_ID.pop(tid, None)
            self.custom_specs = [sp for sp in self.custom_specs if sp.get("id") != tid]
            self.save_custom_tasks()
            for w in list(self.teachers):
                await self.send(w, {"type": "catalog", "items": bank.catalog_data()})
                await self.send(w, {"type": "answerkey", "items": self.answer_key_data()})
            return await self.send(ws, {"type": "taskAdded", "ok": True, "deleted": tid})
        if t == "start" and self.session["status"] == "lobby":
            if self.owner_id and self.session.get("preparation"):
                msg = {**msg, **self.session["preparation"]}
            imported = None
            if msg.get("importId"):
                imported = (
                    self.pending_imports.get(msg["importId"])
                    if isinstance(msg["importId"], str)
                    else None
                )
                if imported is None or time.time() - imported["created"] >= 3600:
                    return await self.send(
                        ws,
                        {
                            "type": "startRejected",
                            "error": "This bank expired or was already used. Upload it again.",
                        },
                    )
                self.order = imported["tasks"]
            else:
                ids = msg.get("taskIds")
                if isinstance(ids, list) and ids:
                    available = {t["id"]: t for t in self.available_tasks()}
                    # В комнате преподавателя права перепроверяются на старте: недоступные
                    # вопросы не запускаются и не выбрасываются из выбора молча.
                    if self.owner_id and any(
                        not isinstance(i, str) or i not in available for i in ids
                    ):
                        return await self.send(
                            ws,
                            {
                                "type": "startRejected",
                                "reason": "unavailable",
                                "unavailable": sum(
                                    not isinstance(i, str) or i not in available for i in ids
                                ),
                                "error": "Some selected questions are no longer available to this account. Review the selection and prepare the session again.",
                            },
                        )
                    seen = set()
                    order = []
                    for i in ids:
                        if isinstance(i, str) and i not in seen:
                            seen.add(i)
                            if i in available:
                                order.append(available[i])
                    self.order = order
                else:
                    if self.owner_id:
                        # Пустой выбор не означает «весь банк» без явного подтверждения.
                        if msg.get("allBank") is not True:
                            return await self.send(
                                ws,
                                {
                                    "type": "startRejected",
                                    "reason": "empty",
                                    "error": "Choose a question set or explicitly confirm using the whole permitted bank.",
                                },
                            )
                        owner = accounts.user(self.owner_id)
                        confirmed = msg.get("bankSignature")
                        if confirmed and (not owner or accounts.bank_signature(owner) != confirmed):
                            return await self.send(
                                ws,
                                {
                                    "type": "startRejected",
                                    "reason": "changed",
                                    "error": "Your permitted bank changed after you confirmed it. Review the composition and confirm again.",
                                },
                            )
                    self.order = self.select_tasks()
            if not self.order:
                if self.owner_id:
                    await self.send(
                        ws,
                        {
                            "type": "startRejected",
                            "reason": "empty",
                            "error": "No questions are available to start this session.",
                        },
                    )
                return
            if self.owner_id:
                u = accounts.user(self.owner_id)
                if (
                    not u
                    or not u["active"]
                    or u["suspend_after"]
                    or not all(
                        catalog.section_for(task) in accounts.sections(u) for task in self.order
                    )
                ):
                    return await self.send(
                        ws,
                        {
                            "type": "startRejected",
                            "error": "Subject access denied or account suspended.",
                        },
                    )
            if imported is None and (
                not config.get("paramize") or config["paramize"].get("enabled") is not False
            ):
                self.order = [bank.paramize_task(t) for t in self.order]
            title = self.session.get("title")
            if imported is not None:
                title = msg.get("title", imported["title"])
                if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
                    return await self.send(
                        ws,
                        {
                            "type": "startRejected",
                            "error": "Provide a session name of 1 to 160 characters.",
                        },
                    )
                title = title.strip()
            session_meta = catalog.metadata(
                self.order, title, imported.get("source", "upload") if imported else "library"
            )
            if imported and imported.get("repeatOf") is not None:
                # Точный повтор: новая сессия помнит исходную и происхождение материала.
                session_meta["repeat_of"] = imported["repeatOf"]
                session_meta["origin"] = imported.get("origin", "library")
            session_meta["checker"] = bank.CHECKER_VERSION
            session_meta["attendance_required"] = bool(self.session.get("geo"))
            session_meta["timeLimits"] = self.session.get("timeLimits", {})
            session_meta["feedback_policy"] = self.session.get("reveal", "immediate")
            session_meta["snapshot"] = [
                {
                    **{k: v for k, v in t.items() if not callable(v)},
                    "correctAnswer": bank.answer_text(t),
                }
                for t in self.order
            ]
            self.session["metadata"] = {k: v for k, v in session_meta.items() if k != "snapshot"}
            self.session["test"] = bool(msg.get("test"))
            if self.session["test"]:
                self.session["id"] = "test-" + str(int(time.time() * 1000))
            else:
                self.session["id"] = db.create_session(self.current_stream, session_meta)
                db.set_session_status(self.session["id"], "running")
                if self.owner_id:
                    db._exec(
                        "INSERT INTO session_owners VALUES(?,?,?)",
                        (self.session["id"], self.owner_id, self.room_id),
                    )
                for nick, s in self.by_nick.items():
                    db.record_attendance(self.session["id"], nick, s["icon"], s["ip"])
            if imported is not None:
                self.pending_imports.pop(msg["importId"], None)
            self.session["status"] = "running"
            self.intermission = False
            await self.begin_round(0)
            return
        if t == "finish" and self.session["status"] == "running":
            self._cancel_timers()
            self.intermission = False
            await self.finish_game()
            return
        if t == "pause":
            return await self.pause_round()
        if t == "resume":
            return await self.resume_round()
        if t == "skip":
            return await self.skip_round()
        if t == "addTime":
            return await self.add_round_time(
                msg["ms"] if isinstance(msg.get("ms"), (int, float)) else 15000
            )
        if t == "kick" and msg.get("nick"):
            s = self.by_nick.get(msg["nick"])
            if s:
                s["kicked"] = True
                self.round_answered.discard(s["nick"])
                for w in [w for w, st in list(self.students.items()) if st is s]:
                    await self.send(w, {"type": "kicked"})
                    self.students.pop(w, None)
                    try:
                        await w.close()
                    except Exception:
                        pass
                self.by_nick.pop(msg["nick"], None)
                await self.broadcast_teacher()
                if self.session["status"] == "running" and not self.intermission:
                    await self.maybe_end_round()
            return
        if t == "setStream" and self.session["status"] == "lobby":
            try:
                n = int(msg.get("stream"))
            except (TypeError, ValueError):
                return
            if 0 < n < 100000:
                self.current_stream = n
                try:
                    if self.session["id"] and not self.session["test"]:
                        db.set_session_stream(self.session["id"], n)
                except Exception:
                    pass
                await self.broadcast_teacher()
            return
        if t == "exportGrades":
            gcfg = config.get("gsheets") or {}
            if not gcfg.get("enabled"):
                return await self.send(
                    ws,
                    {
                        "type": "gradesExport",
                        "ok": False,
                        "error": "Google Sheets export is disabled (gsheets.enabled).",
                    },
                )
            logins = [s["nick"] for s in self.by_nick.values() if not s["kicked"]]
            if not logins:
                return await self.send(
                    ws,
                    {"type": "gradesExport", "ok": False, "error": "No participants to export."},
                )
            dry = msg.get("dryRun", True) is not False  # по умолчанию «предпросмотр»
            try:
                report = await asyncio.to_thread(
                    gsheets.export_grades, gcfg, self.current_stream, logins, dry
                )
                await self.send(
                    ws, {"type": "gradesExport", "ok": True, "dryRun": dry, "report": report}
                )
            except Exception as e:
                await self.send(ws, {"type": "gradesExport", "ok": False, "error": str(e)})
            return
        if t == "reset":
            self._cancel_timers()
            self.session = {"id": None, "status": "lobby", "test": False}
            self.students.clear()
            self.by_nick.clear()
            self.order = []
            self.round = -1
            self.round_answered = set()
            self.round_perm = None
            self.intermission = False
            self.paused = False
            self.pause_remain = 0
            self.save_snapshot()  # лобби пустое — снимок удалится
            await self.broadcast_teacher()
            return


game = Game()
# Восстанавливаем прерванную сессию из снимка (если процесс падал посреди игры).
_restored_running = game.load_snapshot()
rooms = {"": game}
for _row in db._all("SELECT * FROM room_owners"):
    _room_game = Game(_row["owner_id"], _row["room"])
    _room_game.load_snapshot()
    rooms[_row["room"]] = _room_game


def new_room(u):
    if u["suspend_after"]:
        from fastapi import HTTPException

        raise HTTPException(403, "Access ends after the current class.")
    active = [
        g
        for g in rooms.values()
        if g.owner_id == u["id"] and g.session["status"] in ("lobby", "running")
    ]
    if len(active) >= 5:
        from fastapi import HTTPException

        raise HTTPException(
            409, "Close or finish an existing room before creating another (limit 5)."
        )
    rid = secrets.token_urlsafe(12)
    g = Game(u["id"], rid)
    g.build_qr()
    rooms[rid] = g
    db._exec("INSERT INTO room_owners VALUES(?,?,?)", (rid, u["id"], int(time.time())))
    return g


# Фоновые задачи (ротация QR, чистка nonce, снимки состояния). Храним ссылки,
# чтобы их не собрал GC.
_BG_TASKS: set[asyncio.Task] = set()

# ================================================================ FastAPI
API_DESCRIPTION = """
**AlgoClimb** runs isolated teacher-owned classroom rooms in a single FastAPI process.
Use **one Uvicorn worker**. HTTP endpoints are listed below; live events use WebSockets.

### Screens
- `/`: student screen, with questions in the bank's original language.
- `/teacher`: teacher controls, protected by a private access key.
- `/answers`: private teacher answer key.
- `/debug`: local testing launcher.

### Teacher WebSocket
Connect to `ws(s)://<host>/teacher?key=<TEACHER_KEY>`.
The server sends `answerkey`, `catalog`, `taskTemplates` and `state`.
Commands include `start` (optional `taskIds` and `test`), `pause`, `resume`,
`addTime` (`ms`), `skip`, `finish`, `reset`, `getStats` and `setStream`.

### Student WebSocket
Connect to `ws(s)://<host>/`. Send `join` with `nick` and `icon`.
When QR rotation is enabled, initial entry also needs the QR `token` and a fresh
`nonce` from `/api/nonce`. Clients that store reconnect secrets send `resumeProtocol: 1`.
Use the `resume` secret from `joined` to reconnect a protected nickname; a shared
QR cannot replace it. Older pages retain session-scoped nickname compatibility.
Rejoining a finished session also returns `sessionend` with the final review.
The server sends `joined` or `rejected`, then `task`, `answered`, `roundover`,
`paused`, `resumed`, `addtime` and `sessionend` events as the session progresses.

Submit an answer using `type: "answer"`, `taskId` and a type-specific `payload`:
- choice: `{"choice": 0}` (index in the shuffled public options)
- graph: `{"edges": [["A", "B"]]}`
- order: `{"order": ["A", "B"]}`
- sort: `{"array": [1, 2, 3]}`
- blank: `{"blanks": ["answer"]}`

`answerRejected` includes `taskId`, a `reason` (`paused`, `expired`, or
`invalid_payload`) and an English `message`. It does not consume the attempt.
A valid but incorrect answer does consume the attempt. Duplicate submissions are ignored.
"""

tags_metadata = [
    {"name": "Access", "description": "One-time sign-in nonces and access checks."},
    {"name": "Export", "description": "Analytics exports (teacher key required)."},
    {"name": "Pages", "description": "Student, teacher and debug screens."},
]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Старт: печатаем адреса/ключ и поднимаем фоновые задачи (ротация QR, чистка nonce).
    game.build_qr()
    print(f"\n  AlgoClimb (FastAPI) запущен · хранилище: {db.backend} · банк: {bank.BANK_SOURCE}")
    print(
        f"  КЛЮЧ ПРЕПОДАВАТЕЛЯ: {TEACHER_KEY}  (введите на экране учителя; НЕ показывайте студентам)"
    )
    print(f"  Преподаватель: http://localhost:{PORT}/teacher")
    for ip in local_ips():
        print(f"  Студенты:      http://{ip}:{PORT}/")

    async def qr_loop():
        while config["qrRotation"].get("enabled"):
            await asyncio.sleep(sec._interval_ms() / 1000)
            for current in list(rooms.values()):
                async with current.lock:
                    current.build_qr()
                    await current.broadcast_teacher()

    async def nonce_loop():
        while True:
            await asyncio.sleep(60)
            sec.sweep()

    async def teacher_flush_loop():
        # Схлопываем залпы обновлений экрана преподавателя: если накопился
        # «грязный» флаг, рассылаем полное состояние не чаще раза в окно. Для
        # человека счётчик «ответили N/30» дёргается так же, а на залпе из 100+
        # ответов выходит 1–2 тяжёлые рассылки вместо сотни.
        while True:
            await asyncio.sleep(0.3)
            for current in list(rooms.values()):
                if current._teacher_dirty:
                    async with current.lock:
                        await current.broadcast_teacher()

    async def stale_loop():
        # Выбрасываем «мёртвые» сокеты, от которых давно нет даже ping.
        while True:
            await asyncio.sleep(5)
            try:
                for current in list(rooms.values()):
                    async with current.lock:
                        current.reap_stale()
            except Exception as e:
                print("[stale] ошибка в фоновом цикле:", e)

    async def snapshot_loop():
        # Периодически сохраняем состояние живой сессии на диск. Худший случай при
        # падении — потеря ~2 секунд прогресса. Под game.lock, чтобы снимок был
        # консистентным (не попал на середину обновления очков).
        while True:
            await asyncio.sleep(2)
            try:
                for current in list(rooms.values()):
                    async with current.lock:
                        await current.watchdog_tick()
                        current.save_snapshot()
                    if current.room_id and current.session["status"] == "finished":
                        finished_at = current.session.setdefault("finishedAt", int(time.time()))
                        if time.time() - finished_at > 86400:
                            for socket_ws in list(current.students) + list(current.teachers):
                                await socket_ws.close(code=1000)
                            current._cancel_timers()
                            rooms.pop(current.room_id, None)
                            db._exec("DELETE FROM room_owners WHERE room=?", (current.room_id,))
                            current.snapshot_file.unlink(missing_ok=True)
                    # Сначала расклиниваем зависшую паузу, потом снимаем снимок,
                    # чтобы на диск попало уже восстановленное состояние.

            except Exception as e:
                print("[snapshot/watchdog] ошибка в фоновом цикле:", e)

    # Восстановленную игру нужно «дотолкнуть»: досоздать таймер текущего раунда.
    for current in list(rooms.values()):
        current.build_qr()
        if current.session["status"] == "running":
            await current.reschedule_after_restore()

    # Держим ссылки на фоновые задачи, иначе сборщик мусора может их прервать.
    if config["qrRotation"].get("enabled"):
        _BG_TASKS.add(asyncio.create_task(qr_loop()))
    _BG_TASKS.add(asyncio.create_task(nonce_loop()))
    _BG_TASKS.add(asyncio.create_task(teacher_flush_loop()))
    _BG_TASKS.add(asyncio.create_task(snapshot_loop()))
    _BG_TASKS.add(asyncio.create_task(stale_loop()))

    yield

    # Остановка: гасим фоновые задачи и сохраняем финальный снимок (на случай
    # штатного рестарта контейнера посреди игры — поднимемся с того же места).
    for t in _BG_TASKS:
        t.cancel()
    _BG_TASKS.clear()
    for current in list(rooms.values()):
        async with current.lock:
            current.save_snapshot()


# Swagger (/docs, /redoc, /openapi.json) показываем только в debug-режиме или при
# явном DOCS=1 — чтобы на реальном занятии студенты не видели описание API.
_show_docs = config["debug"].get("enabled") or os.environ.get("DOCS") == "1"

app = FastAPI(
    title="AlgoClimb API",
    version="1.0.0",
    description=API_DESCRIPTION,
    openapi_tags=tags_metadata,
    contact={"name": "AlgoClimb"},
    lifespan=lifespan,
    docs_url="/docs" if _show_docs else None,
    redoc_url="/redoc" if _show_docs else None,
    openapi_url="/openapi.json" if _show_docs else None,
)


workspace.register(app, rooms, new_room, TEACHER_KEY)
register_developer_api(app, game, TEACHER_KEY)


def client_ip(scope_client, headers):
    xff = headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip().replace("::ffff:", "")
    return (scope_client[0] if scope_client else "").replace("::ffff:", "")


@app.get("/healthz", include_in_schema=False)
async def healthz():
    # Лёгкая проверка живости для Docker healthcheck. Отвечает, только если
    # event loop обрабатывает запросы — «зависший» процесс сюда не ответит,
    # и контейнер будет помечен unhealthy (перезапуск — через autoheal).
    return PlainTextResponse("ok")


# ---------------------------------------------------------------- HTTP-маршруты
@app.get(
    "/api/nonce",
    tags=["Access"],
    summary="Issue a one-time student sign-in nonce",
    description=(
        "Возвращает свежий `nonce` (живёт ~2 минуты, сгорает после первого входа) и "
        "`serverTime` для синхронизации таймеров. Student screen дёргает это перед `join`."
    ),
    responses={
        200: {
            "description": "Nonce issued",
            "content": {
                "application/json": {
                    "example": {"nonce": "x7Kq9fLp2mAb", "serverTime": 1738000000000}
                }
            },
        },
    },
)
async def api_nonce(request: Request):
    return JSONResponse(
        {"nonce": sec.issue_nonce(), "serverTime": int(time.time() * 1000)},
        headers={"Cache-Control": "no-store"},
    )


@app.get(
    "/export/analytics.xlsx",
    tags=["Export"],
    summary="Export analytics to Excel (.xlsx)",
    description=(
        "Download session analytics. Requires the teacher key. "
        "The optional stream parameter filters by class group."
    ),
    responses={
        200: {
            "description": "XLSX file",
            "content": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {}},
        },
        403: {"description": "Teacher access key required"},
        500: {"description": "Export failed"},
    },
)
async def export_xlsx(
    key: str = Query("", description="Teacher access key"),
    stream: str | None = Query(None, description="Class group (optional)"),
):
    if accounts.initialized() or key.strip() != TEACHER_KEY:
        return PlainTextResponse("Teacher access key required", status_code=403)
    try:
        from analytics import build_xlsx

        # Excel собирается в отдельном потоке: в event loop это блокировало
        # всех студентов на время выгрузки.
        buf = await asyncio.to_thread(lambda: build_xlsx(analytics_sheets(stream, AC)))
        fname = f"algoclimb-analytics-{time.strftime('%Y-%m-%d')}.xlsx"
        from urllib.parse import quote

        return Response(
            content=buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except Exception as e:
        return PlainTextResponse("Export failed: " + str(e), status_code=500)


@app.get(
    "/debug",
    response_class=HTMLResponse,
    tags=["Pages"],
    summary="Debug launcher",
    description=(
        "Links to student, teacher and answer-key screens. "
        "With DEBUG=1, localhost visitors can see the teacher key."
    ),
)
async def debug_page(request: Request):
    ip = client_ip(request.scope.get("client"), request.headers)
    show_key = bool(config["debug"].get("enabled") and is_loopback(ip))
    on = config["debug"].get("enabled")
    key_block = (
        f'<div class="key"><span class="lab">Teacher access key</span><code id="k">{TEACHER_KEY}</code>'
        "<button onclick=\"navigator.clipboard&&navigator.clipboard.writeText(document.getElementById('k').textContent)\">copy</button></div>"
        if (on and show_key)
        else '<p class="muted">The teacher key is shown only in debug mode on this machine. Find it in the server terminal.</p>'
    )
    off_warn = (
        ""
        if on
        else (
            '<div class="warn">Debug mode is <b>off</b>. Set <code>DEBUG=1</code>, '
            "to join as a student from localhost without a code.</div>"
        )
    )
    html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>AlgoClimb — debug</title>
<style>
  :root{{--bg:#08111f;--panel:#102544;--panel2:#0c1c34;--line:#1d3a63;--accent:#ffd23f;--blue:#5aa9ff;--text:#e8eef7;--muted:#8195b4}}
  *{{box-sizing:border-box}}body{{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
    background:radial-gradient(1200px 700px at 70% -10%,#14385f,#0c1d36 45%,#08111f);color:var(--text);min-height:100vh}}
  .wrap{{max-width:760px;margin:0 auto;padding:26px}}
  .logo{{font-weight:800;font-size:24px;margin-bottom:2px}}.logo b{{color:var(--accent)}}
  .tag{{font-size:13px;color:var(--muted);margin-bottom:20px}}
  .grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
  a.card{{display:block;text-decoration:none;color:var(--text);background:linear-gradient(180deg,var(--panel),var(--panel2));
    border:1px solid var(--line);border-radius:14px;padding:18px 18px 16px;transition:.15s}}
  a.card:hover{{border-color:var(--accent);transform:translateY(-2px)}}
  .card .h{{font-weight:800;font-size:17px;margin-bottom:4px}}
  .card .d{{font-size:13px;color:var(--muted);line-height:1.4}}
  .card.wide{{grid-column:1/-1}}
  .key{{margin:20px 0 6px;display:flex;align-items:center;gap:10px;flex-wrap:wrap;background:#0c1c34;border:1px solid var(--line);border-radius:12px;padding:12px 14px}}
  .key .lab{{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:1px;font-weight:800}}
  .key code{{font-size:20px;letter-spacing:2px;color:var(--accent);font-weight:800}}
  .key button{{margin-left:auto;background:var(--accent);color:#10243f;border:none;border-radius:8px;padding:7px 12px;font-weight:800;cursor:pointer}}
  .muted{{color:var(--muted);font-size:13px}}
  .warn{{background:#3a2a16;border:1px solid #6b4b2b;border-radius:10px;padding:12px 14px;color:#ffd9a0;font-size:13px;margin:16px 0}}
  .hint{{margin-top:18px;font-size:13px;color:var(--muted);line-height:1.5}}
  code{{background:#0a1830;border:1px solid var(--line);border-radius:6px;padding:1px 6px;color:#bfe0ff}}
</style></head><body><div class="wrap">
  <div class="logo">Algo<b>Climb</b> · debug</div>
  <div class="tag">Open each screen on this machine. Links open in a new tab.</div>
  {off_warn}
  <div class="grid">
    <a class="card" href="/teacher" target="_blank"><div class="h">🎛 Teacher</div><div class="d">Session controls, analytics and the answer key. Access key required.</div></a>
    <a class="card" href="/" target="_blank"><div class="h">🧑‍🎓 Student</div><div class="d">Student screen. Localhost access requires no code in debug mode.</div></a>
    <a class="card wide" href="/answers" target="_blank"><div class="h">🔑 Answer key</div><div class="d">Question bank answers (teachers only).</div></a>
  </div>
  {key_block}
</div></body></html>"""
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".json": "application/json",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def _serve(rel):
    p = (PUBLIC / rel).resolve()
    if not str(p).startswith(str(PUBLIC.resolve())) or not p.is_file():
        return PlainTextResponse("not found", status_code=404)
    return Response(
        content=p.read_bytes(), media_type=_MIME.get(p.suffix, "application/octet-stream")
    )


@app.get(
    "/",
    tags=["Pages"],
    summary="Student screen",
    description="Student screen (`student.html`); communicates over WebSocket `/`.",
)
async def root_page():
    return _serve("student.html")


@app.get(
    "/teacher",
    tags=["Pages"],
    summary="Teacher dashboard",
    description="Teacher dashboard (`teacher.html`); controls use WebSocket `/teacher?key=...`.",
)
async def teacher_page():
    return _serve("workspace.html") if accounts.initialized() else _serve("teacher.html")


@app.get(
    "/answers",
    tags=["Pages"],
    summary="Answer key",
    description="Question bank answer key (`answers.html`).",
)
async def answers_page():
    return _serve("answers.html")


@app.get("/{path:path}", include_in_schema=False)
async def static_files(path: str):
    return _serve(path)


# ---------------------------------------------------------------- WebSocket
@app.websocket("/teacher")
async def teacher_ws(ws: WebSocket):
    await ws.accept()
    origin = ws.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != ws.headers.get("host"):
        await ws.close(code=1008)
        return
    g = game
    u = None
    if accounts.initialized():
        try:
            u = accounts.current(ws)
            candidate = rooms.get(ws.query_params.get("room", ""))
            if not candidate:
                await ws.close(code=1008)
                return
            g = candidate
            if g.owner_id != u["id"] and u["role"] != "admin":
                await ws.close(code=1008)
                return
        except Exception:
            await ws.close(code=1008)
            return
    elif (ws.query_params.get("key") or "").strip() != TEACHER_KEY:
        await game.send(ws, {"type": "rejected", "reason": "Invalid teacher access key."})
        await ws.close(code=1008)
        return
    g.teachers.add(ws)
    await g.send(ws, {"type": "answerkey", "items": g.answer_key_data()})
    await g.send(ws, {"type": "catalog", "items": bank.catalog_data() if not u else []})
    await g.send(ws, {"type": "taskTemplates", "graph": bank.graph_template_list()})
    async with g.lock:
        await g.broadcast_teacher()
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            if not isinstance(msg, dict):
                continue
            if u:
                u = accounts.current(ws)
                if msg.get("type") == "start" and u["suspend_after"]:
                    continue
                # Legacy bulk mutation/export endpoints must never cross account boundaries.
                if msg.get("type") in (
                    "wipeData",
                    "getStats",
                    "exportGrades",
                    "addTask",
                    "deleteTask",
                    "reset",
                ):
                    continue
            if await g.handle_teacher_db(ws, msg):
                continue
            async with g.lock:
                await g.handle_teacher(ws, msg)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        g.teachers.discard(ws)
        g._teacher_qr_seen.pop(ws, None)


@app.websocket("/")
async def student_ws(ws: WebSocket):
    game = rooms.get(ws.query_params.get("room", ""))
    if game is None:
        await ws.accept()
        await ws.close(code=1008)
        return
    ws.scope["connection_id"] = secrets.token_hex(6)
    ws.scope["last_rx"] = time.monotonic()
    await ws.accept()
    game.log_connection(ws, "opened")
    ip = client_ip(ws.scope.get("client"), ws.headers)
    try:
        while True:
            raw = await ws.receive_text()
            if ws.scope.get("algoclimb_dropped"):
                # Сервер уже списал это соединение (таймаут отправки, молчание,
                # вход с другой вкладки) — завершаем обработчик, сокет закроется.
                break
            ws.scope["last_rx"] = time.monotonic()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "ping":
                # Heartbeat does not wait for the game lock or touch SQLite.
                student = game.students.get(ws)
                if student is not None and "diag" in msg:
                    game.note_client_diag(student, msg["diag"])
                await game.send(ws, {"type": "pong"})
                continue
            async with game.lock:
                await game.handle_student(ws, msg, ip)
    except WebSocketDisconnect as exc:
        ws.scope["close_code"] = exc.code
        ws.scope["close_cause"] = "closed"
        game.log_connection(ws, "closed", code=exc.code)
    except Exception as exc:
        ws.scope["close_cause"] = "socket_error"
        game.log_connection(ws, "socket_error", error=type(exc).__name__)
    finally:
        async with game.lock:
            await game.on_student_disconnect(ws)
