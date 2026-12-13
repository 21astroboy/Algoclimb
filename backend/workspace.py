"""Account workspace HTTP API; all expensive reads run outside game locks."""

import asyncio
import json
import math
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

import accounts as ac
import catalog
import db
import repeat
import task_editor
from developer_api import read_json as _read_json
from developer_api import session_info
from import_bank import validate_tasks

_ATTEMPTS: dict[str, deque] = defaultdict(deque)


async def read_json(request):
    value = await _read_json(request)
    if not isinstance(value, dict):
        raise HTTPException(400, "Provide a JSON object.")
    return value


def limited(request):
    # Do not trust arbitrary X-Forwarded-For. Uvicorn resolves trusted proxies.
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    if len(_ATTEMPTS) > 5000:
        for key in list(_ATTEMPTS):
            if not _ATTEMPTS[key] or _ATTEMPTS[key][-1] < now - 900:
                _ATTEMPTS.pop(key, None)
    q = _ATTEMPTS[ip]
    while q and q[0] < now - 900:
        q.popleft()
    if len(q) >= 20:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    q.append(now)


def text(body, key, maximum=160):
    value = body.get(key)
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise HTTPException(400, f"Provide {key} (1–{maximum} characters).")
    return value.strip()


def publication_sets(owner, visibility="personal"):
    if not owner or not owner["active"]:
        return []
    sections = ac.sections(owner)
    return [
        row
        for row in db._all(
            """SELECT id, section, title FROM teacher_sets
               WHERE owner_id=? AND visibility=? ORDER BY section, title, id""",
            (owner["id"], visibility),
        )
        if row["section"] in catalog.SECTIONS and row["section"] in sections
    ]


def request_target_label(row):
    if row["kind"] == "subject_access":
        return catalog.SECTIONS.get(row["title"], row["title"])
    if row["kind"] == "publish" and row["set_title"] is not None:
        section = row["set_section"]
        return f"{catalog.SECTIONS.get(section, section)} · {row['set_title']}"
    return row["title"]


def email(body):
    value = text(body, "email", 254).lower()
    if "@" not in value or " " in value:
        raise HTTPException(400, "Invalid email login.")
    return value


def allowed_sections(body):
    value = body.get("sections")
    if not isinstance(value, list) or not all(s in catalog.SECTIONS for s in value):
        raise HTTPException(400, "Choose valid subject sections.")
    return sorted(set(value))


def distance(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371000 * 2 * math.asin(min(1, math.sqrt(h)))


def coordinates(body):
    values = [body.get(k) for k in ("latitude", "longitude", "accuracy")]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        raise HTTPException(400, "Provide finite coordinates and accuracy.")
    lat, lon, accuracy = values
    if not -90 <= lat <= 90 or not -180 <= lon <= 180 or not 0 <= accuracy <= 100000:
        raise HTTPException(400, "Invalid coordinates or accuracy.")
    return lat, lon, accuracy


def geo_status(d, radius, uncertainty):
    if uncertainty > radius or abs(d - radius) <= uncertainty:
        return "needs_review"
    return "in_zone" if d + uncertainty < radius else "outside"


def location_settings(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(400, "Provide a location object or null.")
    lat, lon, accuracy = coordinates(value)
    radius = value.get("radius")
    if type(radius) not in (int, float) or not math.isfinite(radius) or not 50 <= radius <= 5000:
        raise HTTPException(400, "Radius must be 50–5000 meters.")
    if accuracy > radius:
        raise HTTPException(400, "Teacher location is too imprecise. Retry or use a larger radius.")
    return {"latitude": lat, "longitude": lon, "accuracy": accuracy, "radius": radius}


def can_review_session(u, sid):
    """Attendance decisions belong to the session owner (or an administrator)."""
    if u["role"] == "admin":
        return True
    owners = db._all("SELECT owner_id FROM session_owners WHERE session_id=?", (sid,))
    return bool(owners and owners[0]["owner_id"] == u["id"])


def register(app, rooms, new_room, teacher_key):
    def room_for(u, room_id):
        g = rooms.get(room_id)
        if g is None or (g.owner_id != u["id"] and u["role"] != "admin"):
            raise HTTPException(404, "Room not found.")
        return g

    def login_response(u, request):
        token = secrets.token_urlsafe(32)
        db._exec(
            "INSERT INTO account_logins VALUES(?,?,?)",
            (ac.digest(token), u["id"], int(time.time()) + 43200),
        )
        response = JSONResponse(ac.public(u))
        response.set_cookie(
            ac.COOKIE,
            token,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            max_age=43200,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.middleware("http")
    async def workspace_safety(request, call_next):
        if request.url.path.startswith("/api/workspace") and request.method not in (
            "GET",
            "HEAD",
            "OPTIONS",
        ):
            origin = request.headers.get("origin")
            expected = f"{request.url.scheme}://{request.url.netloc}"
            if origin and origin != expected:
                return JSONResponse({"detail": "Cross-origin request blocked."}, 403)
        response = await call_next(request)
        if request.url.path.startswith("/api/workspace"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.get("/workspace", response_class=HTMLResponse)
    async def workspace_page():
        return HTMLResponse(
            (Path(__file__).parent.parent / "frontend/workspace.html").read_text(),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/workspace/status")
    async def setup_status():
        return {
            "initialized": ac.initialized(),
            "email_delivery": "administrator",
            "sections": catalog.SECTIONS,
        }

    @app.post("/api/workspace/setup")
    async def setup(request: Request):
        limited(request)
        body = await read_json(request)
        if ac.initialized():
            raise HTTPException(409, "Owner account already exists.")
        if not secrets.compare_digest(str(body.get("key", "")), teacher_key):
            raise HTTPException(401, "Invalid bootstrap key.")
        uid = secrets.token_hex(12)
        hashed = await asyncio.to_thread(ac.password_hash, body.get("password"))
        # Serialize the first-owner check to avoid parallel bootstrap races.
        with db._lock, db._conn:
            if db._conn.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
                raise HTTPException(409, "Owner account already exists.")
            db._conn.execute(
                "INSERT INTO users(id,email,name,subject,password,role,sections) VALUES(?,?,?,?,?,?,?)",
                (
                    uid,
                    email(body),
                    text(body, "name"),
                    text(body, "subject"),
                    hashed,
                    "admin",
                    json.dumps(list(catalog.SECTIONS)),
                ),
            )
            db._conn.execute("UPDATE developer_keys SET revoked=1 WHERE owner_id IS NULL")
        ac.audit(uid, "owner_created", uid)
        return login_response(ac.user(uid), request)

    @app.post("/api/workspace/login")
    async def login(request: Request):
        limited(request)
        body = await read_json(request)
        rows = db._all("SELECT id FROM users WHERE email=?", (text(body, "email", 254).lower(),))
        u = ac.user(rows[0]["id"]) if rows else None
        if (
            not u
            or not u["active"]
            or not await asyncio.to_thread(ac.password_ok, body.get("password"), u["password"])
        ):
            raise HTTPException(401, "Invalid login or password, or access suspended.")
        return login_response(u, request)

    @app.post("/api/workspace/logout")
    async def logout(request: Request):
        db._exec(
            "DELETE FROM account_logins WHERE hash=?",
            (ac.digest(request.cookies.get(ac.COOKIE, "")),),
        )
        response = JSONResponse({"ok": True})
        response.delete_cookie(ac.COOKIE)
        return response

    @app.get("/api/workspace/me")
    async def me(request: Request):
        return ac.public(ac.current(request))

    @app.post("/api/workspace/account")
    async def update_account(request: Request):
        u = ac.current(request)
        body = await read_json(request)
        if not await asyncio.to_thread(ac.password_ok, body.get("current_password"), u["password"]):
            raise HTTPException(403, "Current password is incorrect.")
        hashed = await asyncio.to_thread(ac.password_hash, body.get("password"))
        db._exec(
            "UPDATE users SET name=?,subject=?,password=? WHERE id=?",
            (text(body, "name"), text(body, "subject"), hashed, u["id"]),
        )
        ac.revoke_all(u["id"])
        ac.audit(u["id"], "profile_password_changed", u["id"])
        return login_response(ac.user(u["id"]), request)

    @app.post("/api/workspace/activate")
    async def activate(request: Request):
        limited(request)
        body = await read_json(request)
        token_hash = ac.digest(text(body, "token", 256))
        hashed = await asyncio.to_thread(ac.password_hash, body.get("password"))
        with db._lock, db._conn:
            row = db._conn.execute(
                "SELECT * FROM account_tokens WHERE hash=? AND used=0 AND expires>?",
                (token_hash, int(time.time())),
            ).fetchone()
            if not row:
                raise HTTPException(
                    400, "Invitation/recovery link is expired, cancelled or already used."
                )
            if row["kind"] == "invite":
                uid = secrets.token_hex(12)
                if db._conn.execute(
                    "SELECT 1 FROM users WHERE email=?", (row["email"],)
                ).fetchone():
                    raise HTTPException(409, "Email already registered. Request password recovery.")
                db._conn.execute(
                    "INSERT INTO users(id,email,name,subject,password,role,sections) VALUES(?,?,?,?,?,'teacher',?)",
                    (
                        uid,
                        row["email"],
                        text(body, "name"),
                        text(body, "subject"),
                        hashed,
                        row["sections"],
                    ),
                )
            else:
                uid = row["user_id"]
                existing = db._conn.execute(
                    "SELECT active FROM users WHERE id=?", (uid,)
                ).fetchone()
                if not existing or not existing["active"]:
                    raise HTTPException(403, "Account is suspended.")
                db._conn.execute("UPDATE users SET password=? WHERE id=?", (hashed, uid))
                db._conn.execute("DELETE FROM account_logins WHERE user_id=?", (uid,))
                db._conn.execute("UPDATE developer_keys SET revoked=1 WHERE owner_id=?", (uid,))
            db._conn.execute("UPDATE account_tokens SET used=1 WHERE hash=?", (token_hash,))
        ac.audit(uid, "account_activated_or_recovered", uid)
        return login_response(ac.user(uid), request)

    @app.get("/api/workspace/catalog")
    async def get_catalog(request: Request):
        u = ac.current(request)
        tasks = await asyncio.to_thread(ac.catalog_tasks, u)
        editable = {
            row["id"]
            for row in db._all(
                "SELECT id FROM teacher_sets WHERE owner_id=? AND visibility='personal'",
                (u["id"],),
            )
        }
        return {
            "sections": {s: catalog.SECTIONS[s] for s in ac.sections(u)},
            "tasks": [
                {
                    "id": t["id"],
                    "title": t["title"],
                    "prompt": t["prompt"],
                    "type": t["type"],
                    "level": t.get("level", 1),
                    "section": catalog.section_for(t),
                    "set": catalog.set_for(t),
                    "setName": t.get("setName")
                    or catalog.set_label(catalog.set_for(t), catalog.section_for(t)),
                    "version": t.get("version", 1),
                    "editable": catalog.set_for(t) in editable,
                }
                for t in tasks
            ],
        }

    @app.post("/api/workspace/import")
    async def import_bank(request: Request):
        u = ac.current(request)
        body = await read_json(request)
        title = text(body, "title")
        tasks = await asyncio.to_thread(validate_tasks, body.get("tasks"))
        section = body.get("section")
        if section not in ac.sections(u):
            raise HTTPException(403, "Subject access required.")
        if body.get("mode") not in ("once", "permanent"):
            raise HTTPException(400, "Choose once or permanent.")
        set_id = "personal-" + secrets.token_hex(12)
        for i, t in enumerate(tasks):
            t.pop("archived", None)
            t.update(id=f"{set_id}-{i}", section=section, block=set_id, setName=title, version=1)
        if body["mode"] == "permanent":
            db._exec(
                "INSERT INTO teacher_sets(id,owner_id,section,title,tasks) VALUES(?,?,?,?,?)",
                (set_id, u["id"], section, title, json.dumps(tasks, ensure_ascii=False)),
            )
            ac.audit(u["id"], "set_saved", set_id)
            return {"set_id": set_id, "count": len(tasks)}
        g = new_room(u)
        key = secrets.token_urlsafe(24)
        g.pending_imports[key] = {"tasks": tasks, "title": title, "created": time.time()}
        g.save_snapshot()
        return {"room": g.room_id, "import_id": key, "count": len(tasks)}

    # ---------- personal question editor ----------
    def revision_of(rows, set_id):
        """Latest recorded revision; imported sets that were never edited are revision 1."""
        found = rows.execute(
            "SELECT COALESCE(MAX(revision), 1) FROM teacher_set_versions WHERE set_id=?",
            (set_id,),
        ).fetchone()
        return found[0]

    def set_summary(row, revision):
        tasks = json.loads(row["tasks"])
        return {
            "id": row["id"],
            "title": row["title"],
            "section": row["section"],
            "visibility": row["visibility"],
            "revision": revision,
            "active": sum(1 for t in tasks if not t.get("archived")),
            "archived": sum(1 for t in tasks if t.get("archived")),
        }

    def editable_set(conn, u, set_id):
        """Lock-held lookup. Only the owner's personal draft may be changed by the editor."""
        row = conn.execute("SELECT * FROM teacher_sets WHERE id=?", (set_id,)).fetchone()
        if not row or (row["owner_id"] != u["id"] and row["visibility"] != "shared"):
            raise HTTPException(404, "Question set not found.")
        if row["owner_id"] != u["id"] or row["visibility"] != "personal":
            raise HTTPException(
                403, "Shared sets cannot be edited. Duplicate the set to make a personal draft."
            )
        if row["section"] not in ac.sections(u):
            raise HTTPException(403, "Subject access required.")
        pending = conn.execute(
            "SELECT 1 FROM teacher_requests WHERE kind='publish' AND title=? AND owner_id=?"
            " AND status='pending'",
            (set_id, u["id"]),
        ).fetchone()
        if pending:
            raise HTTPException(
                409, "A publication request for this set is pending. Wait for the decision."
            )
        return row

    def save_set(conn, u, row, tasks):
        if len(tasks) > task_editor.MAX_TASKS_PER_SET:
            raise HTTPException(400, "A set can contain at most 500 questions.")
        current = revision_of(conn, row["id"])
        revision = current + 1
        now = int(time.time())
        payload = json.dumps(tasks, ensure_ascii=False)
        conn.execute(
            "INSERT OR IGNORE INTO teacher_set_versions(set_id,revision,tasks,author,at)"
            " VALUES(?,?,?,?,?)",
            (row["id"], current, row["tasks"], u["id"], now),
        )
        conn.execute(
            "INSERT INTO teacher_set_versions(set_id,revision,tasks,author,at) VALUES(?,?,?,?,?)",
            (row["id"], revision, payload, u["id"], now),
        )
        changed = conn.execute(
            "UPDATE teacher_sets SET tasks=? WHERE id=? AND tasks=?"
            " AND owner_id=? AND visibility='personal'",
            (payload, row["id"], row["tasks"], u["id"]),
        ).rowcount
        if changed != 1:
            raise HTTPException(409, "The set was changed elsewhere. Reload it and try again.")
        return revision

    def checked(raw, stored=None):
        try:
            return task_editor.check(task_editor.clean(raw, stored))
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    def base_version(body):
        value = body.get("base_version")
        if type(value) is not int or value < 1:
            raise HTTPException(400, "Provide base_version from the loaded question.")
        return value

    @app.post("/api/workspace/tasks/check")
    async def check_task(request: Request):
        ac.current(request)
        body = await read_json(request)
        try:
            return await asyncio.to_thread(task_editor.preview, task_editor.clean(body.get("task")))
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/workspace/sets")
    async def list_sets(request: Request):
        u = ac.current(request)
        rows = db._all(
            "SELECT * FROM teacher_sets WHERE owner_id=? OR visibility='shared' ORDER BY title,id",
            (u["id"],),
        )
        sections = ac.sections(u)
        latest = {
            r["set_id"]: r["revision"]
            for r in db._all(
                "SELECT set_id, MAX(revision) AS revision FROM teacher_set_versions GROUP BY set_id"
            )
        }
        return [
            {
                **set_summary(r, latest.get(r["id"], 1)),
                "editable": r["owner_id"] == u["id"] and r["visibility"] == "personal",
            }
            for r in rows
            if r["section"] in sections
        ]

    @app.post("/api/workspace/sets")
    async def create_set(request: Request):
        ac.current(request)
        body = await read_json(request)
        u = ac.current(request)
        title = text(body, "title")
        section = body.get("section")
        if section not in ac.sections(u):
            raise HTTPException(403, "Subject access required.")
        set_id = "personal-" + secrets.token_hex(12)
        with db._lock, db._conn:
            owned = db._conn.execute(
                "SELECT COUNT(*) FROM teacher_sets WHERE owner_id=?", (u["id"],)
            ).fetchone()[0]
            if owned >= 100:
                raise HTTPException(400, "You can keep at most 100 personal sets.")
            db._conn.execute(
                "INSERT INTO teacher_sets(id,owner_id,section,title,tasks) VALUES(?,?,?,?,'[]')",
                (set_id, u["id"], section, title),
            )
        ac.audit(u["id"], "set_created", set_id)
        return {"set_id": set_id}

    @app.get("/api/workspace/sets/{set_id}")
    async def get_set(set_id: str, request: Request):
        u = ac.current(request)
        rows = db._all("SELECT * FROM teacher_sets WHERE id=? AND owner_id=?", (set_id, u["id"]))
        if not rows or rows[0]["section"] not in ac.sections(u):
            raise HTTPException(404, "Question set not found.")
        row = rows[0]
        pending = db._all(
            "SELECT 1 FROM teacher_requests WHERE kind='publish' AND title=? AND owner_id=?"
            " AND status='pending'",
            (set_id, u["id"]),
        )
        return {
            **set_summary(
                row,
                db._all(
                    "SELECT COALESCE(MAX(revision), 1) AS r FROM teacher_set_versions WHERE set_id=?",
                    (set_id,),
                )[0]["r"],
            ),
            "editable": row["visibility"] == "personal" and not pending,
            "publishPending": bool(pending),
            "tasks": json.loads(row["tasks"]),
        }

    @app.post("/api/workspace/sets/{set_id}/duplicate")
    async def duplicate_set(set_id: str, request: Request):
        ac.current(request)
        body = await read_json(request)
        u = ac.current(request)
        new_id = "personal-" + secrets.token_hex(12)
        with db._lock, db._conn:
            row = db._conn.execute("SELECT * FROM teacher_sets WHERE id=?", (set_id,)).fetchone()
            if not row or (row["owner_id"] != u["id"] and row["visibility"] != "shared"):
                raise HTTPException(404, "Question set not found.")
            if row["section"] not in ac.sections(u):
                raise HTTPException(403, "Subject access required.")
            title = text(body, "title") if "title" in body else "Copy of " + row["title"]
            tasks = [t for t in json.loads(row["tasks"]) if not t.get("archived")]
            copies = []
            for i, t in enumerate(tasks):
                copies.append(
                    {
                        **t,
                        "id": f"{new_id}-{i}",
                        "block": new_id,
                        "setName": title[:160],
                        "version": 1,
                    }
                )
            db._conn.execute(
                "INSERT INTO teacher_sets(id,owner_id,section,title,tasks) VALUES(?,?,?,?,?)",
                (
                    new_id,
                    u["id"],
                    row["section"],
                    title[:160],
                    json.dumps(copies, ensure_ascii=False),
                ),
            )
        ac.audit(u["id"], "set_duplicated", new_id)
        return {"set_id": new_id, "count": len(copies)}

    @app.post("/api/workspace/sets/{set_id}/tasks")
    async def add_task(set_id: str, request: Request):
        ac.current(request)
        body = await read_json(request)
        u = ac.current(request)
        task = checked(body.get("task"))
        with db._lock, db._conn:
            row = editable_set(db._conn, u, set_id)
            task.update(
                id=f"{set_id}-{secrets.token_hex(4)}",
                section=row["section"],
                block=set_id,
                setName=row["title"],
                version=1,
            )
            tasks = [*json.loads(row["tasks"]), task]
            revision = save_set(db._conn, u, row, tasks)
        ac.audit(u["id"], "task_created", task["id"])
        return {"task": task, "revision": revision}

    @app.post("/api/workspace/sets/{set_id}/tasks/{task_id}")
    async def edit_task(set_id: str, task_id: str, request: Request):
        ac.current(request)
        body = await read_json(request)
        u = ac.current(request)
        expected = base_version(body)
        with db._lock, db._conn:
            row = editable_set(db._conn, u, set_id)
            tasks = json.loads(row["tasks"])
            index = next((i for i, t in enumerate(tasks) if t["id"] == task_id), None)
            if index is None:
                raise HTTPException(404, "Question not found.")
            old = tasks[index]
            if old.get("archived"):
                raise HTTPException(409, "The question is archived. Restore it before editing.")
            if old.get("version", 1) != expected:
                raise HTTPException(
                    409, "The question was changed elsewhere. Reload it and try again."
                )
            task = checked(body.get("task"), old)
            task.update(
                id=old["id"],
                section=row["section"],
                block=set_id,
                setName=row["title"],
                version=expected + 1,
            )
            tasks[index] = task
            revision = save_set(db._conn, u, row, tasks)
        ac.audit(u["id"], "task_edited", task_id)
        return {"task": task, "revision": revision}

    @app.post("/api/workspace/sets/{set_id}/tasks/{task_id}/archive")
    async def archive_task(set_id: str, task_id: str, request: Request):
        ac.current(request)
        body = await read_json(request)
        u = ac.current(request)
        expected = base_version(body)
        archived = body.get("archived", True)
        if type(archived) is not bool:
            raise HTTPException(400, "archived must be true or false.")
        with db._lock, db._conn:
            row = editable_set(db._conn, u, set_id)
            tasks = json.loads(row["tasks"])
            index = next((i for i, t in enumerate(tasks) if t["id"] == task_id), None)
            if index is None:
                raise HTTPException(404, "Question not found.")
            old = tasks[index]
            if old.get("version", 1) != expected:
                raise HTTPException(
                    409, "The question was changed elsewhere. Reload it and try again."
                )
            task = {k: v for k, v in old.items() if k != "archived"}
            task["version"] = expected + 1
            if archived:
                task["archived"] = True
            tasks[index] = task
            revision = save_set(db._conn, u, row, tasks)
        ac.audit(u["id"], "task_archived" if archived else "task_restored", task_id)
        return {"task": task, "revision": revision}

    @app.get("/api/workspace/rooms")
    async def get_rooms(request: Request):
        u = ac.current(request)
        return [
            {
                "id": k,
                "status": g.session["status"],
                "participants": len(g.by_nick),
                "title": g.session.get("title")
                or g.session.get("metadata", {}).get("title", "Prepared session"),
                "owner_id": g.owner_id,
            }
            for k, g in rooms.items()
            if k and (g.owner_id == u["id"] or u["role"] == "admin")
        ]

    @app.post("/api/workspace/rooms")
    async def create_room(request: Request):
        u = ac.current(request)
        g = new_room(u)
        return {"id": g.room_id}

    @app.post("/api/workspace/rooms/{rid}/close")
    async def close_room(rid: str, request: Request):
        u = ac.current(request)
        g = room_for(u, rid)
        async with g.lock:
            if g.session["status"] == "running":
                raise HTTPException(409, "Finish the session before closing its room.")
            for ws in list(g.students) + list(g.teachers):
                await ws.close(code=1000)
            g._cancel_timers()
            db._exec("DELETE FROM room_owners WHERE room=?", (rid,))
            rooms.pop(rid, None)
            g.snapshot_file.unlink(missing_ok=True)
        return {"ok": True}

    @app.post("/api/workspace/rooms/{rid}/settings")
    async def settings(rid: str, request: Request):
        u = ac.current(request)
        if u["suspend_after"]:
            raise HTTPException(403, "Account access ends after the current class.")
        g = room_for(u, rid)
        body = await read_json(request)
        async with g.lock:
            if g.session["status"] != "lobby":
                raise HTTPException(409, "Session has already started.")
            limits = body.get("timeLimits", {})
            if (
                not isinstance(limits, dict)
                or not set(limits) <= {"choice", "graph", "order", "sort", "blank"}
                or any(type(v) is not int or not 5 <= v <= 3600 for v in limits.values())
            ):
                raise HTTPException(
                    400,
                    "Time limits must be whole seconds from 5 to 3600 for known question types.",
                )
            geo = location_settings(body.get("geo"))
            title = text(body, "title")
            ids = body.get("taskIds", [])
            permitted_tasks = ac.catalog_tasks(u)
            permitted = {t["id"] for t in permitted_tasks}
            if (
                not isinstance(ids, list)
                or len(ids) > 500
                or not all(isinstance(i, str) and i in permitted for i in ids)
            ):
                raise HTTPException(400, "Choose questions from your permitted library.")
            ids = list(dict.fromkeys(ids))
            import_id = body.get("importId")
            if import_id and import_id not in g.pending_imports:
                raise HTTPException(400, "One-session bank is unavailable.")
            # Пустой выбор — не «весь банк»: его нужно подтвердить отдельным явным флагом.
            all_bank = body.get("allBank", False)
            if type(all_bank) is not bool:
                raise HTTPException(400, "Invalid whole-bank confirmation.")
            all_bank = all_bank and not ids and not import_id
            if not ids and not import_id:
                if not all_bank:
                    raise HTTPException(
                        400,
                        "Choose a question set or explicitly confirm using the whole permitted bank.",
                    )
                if not permitted:
                    raise HTTPException(400, "Your permitted bank has no questions yet.")
            stream = body.get("stream", 1)
            if type(stream) is not int or not 1 <= stream < 100000:
                raise HTTPException(400, "Group must be a number from 1 to 99999.")
            g.session["title"] = title
            g.current_stream = stream
            g.session["preparation"] = {
                "title": title,
                "taskIds": ids,
                "importId": import_id,
                "stream": stream,
                "allBank": all_bank,
                "bankSignature": ac.bank_signature(u, permitted_tasks) if all_bank else None,
            }
            pending = g.pending_imports.get(import_id) if import_id else None
            if pending and pending.get("repeatOf") is not None:
                g.session["preparation"]["repeatOf"] = pending["repeatOf"]
                g.session["preparation"]["importCount"] = len(pending["tasks"])
            g.session["reveal"] = body.get("reveal", "after")
            if g.session["reveal"] not in ("after", "immediate", "teacher"):
                raise HTTPException(400, "Invalid answer reveal setting.")
            if geo is not None:
                g.session["geo"] = geo
            else:
                g.session.pop("geo", None)
            g.session["timeLimits"] = limits.copy()
            g.session["preparation"]["timeLimits"] = limits.copy()
            g.save_snapshot()
        return {"ok": True}

    @app.get("/api/workspace/sessions")
    async def history(request: Request):
        u = ac.current(request)

        def read():
            rows = ac.visible_sessions(u)
            items = []
            for row in rows:
                try:
                    ac.own_session(u, row["id"])
                except HTTPException:
                    continue
                items.append(session_info(row, False))
            return items

        return await asyncio.to_thread(read)

    @app.get("/api/workspace/sessions/{sid}")
    async def report(sid: int, request: Request):
        u = ac.current(request)
        ac.own_session(u, sid)

        def read():
            row = db.history_session(sid)
            if not row:
                raise HTTPException(404, "Session not found.")
            meta = db.get_session_metadata(sid) or {}
            owner = db._all("SELECT room FROM session_owners WHERE session_id=?", (sid,))
            checks = (
                db._all(
                    "SELECT nick,status,distance,accuracy,reviewed_by FROM attendance_checks WHERE room=?",
                    (owner[0]["room"],),
                )
                if owner
                else []
            )
            return {
                "session": session_info(row),
                "questions": meta.get("snapshot", []),
                "answers": db._all(
                    "SELECT nick,task_id,correct,duration_ms,answer_text,points FROM answers WHERE session_id=? ORDER BY id",
                    (sid,),
                ),
                "results": db.history_records(sid, "results", 10000),
                "participants": db.history_records(sid, "attendance", 10000),
                "events": db.history_records(sid, "events", 10000),
                "connections": db.connection_report(sid),
                "checks": checks,
                # Read-only report grants can inspect attendance but not decide it.
                "canReview": bool(owner) and can_review_session(u, sid),
            }

        return await asyncio.to_thread(read)

    @app.get("/api/workspace/sessions/{sid}/repeat")
    async def repeat_plan(sid: int, request: Request):
        """What Repeat would launch: recorded composition, versions, source and options."""
        u = ac.current(request)
        ac.own_session(u, sid)
        return repeat.public(await asyncio.to_thread(repeat.plan, u, sid))

    @app.post("/api/workspace/sessions/{sid}/repeat")
    async def repeat_exact(sid: int, request: Request):
        """Prepare a NEW room from the saved snapshot; the source report is only read."""
        u = ac.current(request)
        ac.own_session(u, sid)
        if u["suspend_after"]:
            raise HTTPException(403, "Account access ends after the current class.")
        planned = await asyncio.to_thread(repeat.plan, u, sid)
        exact = planned["exact"]
        if not exact["available"]:
            raise HTTPException(403 if exact["reason"] == "not_owner" else 409, exact["message"])
        g = new_room(u)
        key = secrets.token_urlsafe(24)
        # Same private, one-hour, one-use channel as a one-session import: nothing is
        # written to teacher_sets, so the snapshot is never published to a library.
        g.pending_imports[key] = {
            "tasks": planned["tasks"],
            "title": planned["title"],
            "created": time.time(),
            "source": "snapshot",
            "origin": planned["source"],
            "repeatOf": sid,
        }
        g.save_snapshot()
        ac.audit(u["id"], "session_repeated_exactly", f"{sid}:{g.room_id}")
        return {
            "room": g.room_id,
            "import_id": key,
            "count": len(planned["tasks"]),
            "title": planned["title"],
        }

    @app.post("/api/workspace/sessions/{sid}/attendance")
    async def review_session_attendance(sid: int, request: Request):
        """Manual presence decision from a saved report; quiz results are never touched."""
        u = ac.current(request)
        ac.own_session(u, sid)
        body = await read_json(request)
        nick = body.get("nick")
        status = body.get("status")

        def write():
            owner = db._all("SELECT room FROM session_owners WHERE session_id=?", (sid,))
            if not owner or not can_review_session(u, sid):
                raise HTTPException(403, "Only the session owner can review attendance.")
            known = isinstance(nick, str) and db._all(
                "SELECT 1 AS found FROM results WHERE session_id=? AND nick=? "
                "UNION SELECT 1 FROM attendance WHERE session_id=? AND nick=?",
                (sid, nick, sid, nick),
            )
            if not known or status not in ("confirmed", "rejected", "needs_review"):
                raise HTTPException(400, "Choose a participant and attendance status.")
            room_id = owner[0]["room"]
            db._exec(
                "INSERT INTO attendance_checks(room,nick,status,reviewed_by,at) VALUES(?,?,?,?,?) ON CONFLICT(room,nick) DO UPDATE SET status=excluded.status,reviewed_by=excluded.reviewed_by,at=excluded.at",
                (room_id, nick, status, u["id"], int(time.time())),
            )
            return room_id

        room_id = await asyncio.to_thread(write)
        g = rooms.get(room_id)
        if g is not None:
            g.mark_teacher_dirty()
        return {"ok": True}

    @app.post("/api/workspace/keys")
    async def create_key(request: Request):
        u = ac.current(request)
        body = await read_json(request)
        token = "ac_dev_" + secrets.token_urlsafe(32)
        kid = secrets.token_hex(12)
        now = int(time.time())
        db._exec(
            "INSERT INTO developer_keys(id,token_hash,name,created_at,expires_at,owner_id) VALUES(?,?,?,?,?,?)",
            (kid, ac.digest(token), text(body, "name", 80), now, now + 86400, u["id"]),
        )
        ac.audit(u["id"], "api_key_created", kid)
        return {"id": kid, "token": token, "expires_at": now + 86400}

    @app.get("/api/workspace/keys")
    async def keys(request: Request):
        u = ac.current(request)
        return db._all(
            "SELECT id,name,created_at,expires_at,revoked,owner_id FROM developer_keys WHERE owner_id=? ORDER BY created_at DESC",
            (u["id"],),
        )

    @app.post("/api/workspace/keys/{kid}/revoke")
    async def revoke(kid: str, request: Request):
        u = ac.current(request)
        rows = db._all("SELECT owner_id FROM developer_keys WHERE id=?", (kid,))
        if not rows or (u["role"] != "admin" and rows[0]["owner_id"] != u["id"]):
            raise HTTPException(404, "Key not found.")
        db.revoke_developer_key(kid)
        ac.audit(u["id"], "api_key_revoked", kid)
        return {"ok": True}

    @app.get("/api/workspace/requests")
    async def requests(request: Request):
        u = ac.current(request)
        is_admin = u["role"] == "admin"
        query = """SELECT r.*, s.title AS set_title, s.section AS set_section
                   FROM teacher_requests r LEFT JOIN teacher_sets s
                   ON r.kind='publish' AND r.title=s.id AND (r.owner_id=s.owner_id OR ?)"""
        args = (is_admin,) if is_admin else (is_admin, u["id"])
        if not is_admin:
            query += " WHERE r.owner_id=?"
        rows = db._all(query + " ORDER BY r.id DESC LIMIT 200", args)
        for row in rows:
            row["target_label"] = request_target_label(row)
            del row["set_title"], row["set_section"]
        return rows

    @app.get("/api/workspace/requests/options")
    async def request_options(request: Request):
        u = ac.current(request)
        return {"sections": catalog.SECTIONS, "sets": publication_sets(u)}

    @app.post("/api/workspace/requests")
    async def submit_request(request: Request):
        ac.current(request)
        body = await read_json(request)
        # Permissions can change while the request body is being read.
        u = ac.current(request)
        kind = body.get("kind")
        if kind not in ("feedback", "subject_access", "new_subject", "publish"):
            raise HTTPException(400, "Invalid request type.")
        if kind == "subject_access":
            title = text(body, "section_id" if "section_id" in body else "title")
            if title not in catalog.SECTIONS:
                raise HTTPException(400, "Choose an existing subject.")
        elif kind == "publish":
            title = text(body, "set_id" if "set_id" in body else "title")
            if not any(row["id"] == title for row in publication_sets(u)):
                raise HTTPException(400, "Choose an available personal set.")
        else:
            title = text(body, "title")
        db._exec(
            "INSERT INTO teacher_requests(owner_id,kind,title,message,created) VALUES(?,?,?,?,?)",
            (u["id"], kind, title, text(body, "message", 4000), int(time.time())),
        )
        return {"ok": True}

    @app.get("/api/workspace/admin")
    async def admin(request: Request):
        ac.current(request, True)
        return {
            "users": [ac.public(ac.user(r["id"])) for r in db._all("SELECT id FROM users")],
            "invitations": db._all(
                "SELECT rowid AS id,email,kind,expires,used FROM account_tokens ORDER BY rowid DESC LIMIT 100"
            ),
            "audit": db._all("SELECT * FROM account_audit ORDER BY id DESC LIMIT 100"),
            "sets": db._all("SELECT id,owner_id,section,title,visibility FROM teacher_sets"),
            "keys": db._all(
                "SELECT id,name,owner_id,expires_at,revoked FROM developer_keys ORDER BY created_at DESC LIMIT 100"
            ),
        }

    @app.post("/api/workspace/admin/sessions/{sid}/access")
    async def share_session(sid: int, request: Request):
        u = ac.current(request, True)
        body = await read_json(request)
        address = email(body)
        if not db.history_session(sid):
            raise HTTPException(404, "Session not found.")
        if body.get("action") == "revoke":
            db._exec("DELETE FROM session_readers WHERE session_id=? AND email=?", (sid, address))
        else:
            permitted = allowed_sections(body)
            if not permitted:
                raise HTTPException(400, "Specify the report's subject sections.")
            meta = db.get_session_metadata(sid) or {}
            required = meta.get("sections", [])
            if required and not set(required).issubset(permitted):
                raise HTTPException(400, "The session contains additional subject sections.")
            targets = db._all(
                "SELECT sections FROM users WHERE email=? AND active=1 UNION ALL SELECT sections FROM account_tokens WHERE email=? AND kind='invite' AND used=0 AND expires>?",
                (address, address, int(time.time())),
            )
            if not targets or not any(
                set(permitted).issubset(json.loads(t["sections"])) for t in targets
            ):
                raise HTTPException(
                    400, "Invite the teacher with the required subject access first."
                )
            db._exec(
                "INSERT INTO session_readers VALUES(?,?,?,?) ON CONFLICT(session_id,email) DO UPDATE SET sections=excluded.sections,granted_by=excluded.granted_by",
                (sid, address, json.dumps(permitted), u["id"]),
            )
        ac.audit(
            u["id"],
            "session_read_access_" + ("revoked" if body.get("action") == "revoke" else "granted"),
            f"{sid}:{address}",
        )
        return {"ok": True}

    @app.post("/api/workspace/admin/invite")
    async def invite(request: Request):
        u = ac.current(request, True)
        body = await read_json(request)
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        kind = body.get("kind", "invite")
        uid = body.get("user_id")
        if kind not in ("invite", "recover"):
            raise HTTPException(400, "Invalid invitation kind.")
        target = ac.user(uid) if kind == "recover" else None
        if kind == "recover" and (not target or not target["active"]):
            raise HTTPException(400, "Choose an active user.")
        address = target["email"] if target else email(body)
        permitted = target["sections"] if target else allowed_sections(body)
        if kind == "recover":
            db._exec("UPDATE account_tokens SET used=1 WHERE user_id=? AND kind='recover'", (uid,))
        db._exec(
            "INSERT INTO account_tokens(hash,user_id,email,kind,sections,expires) VALUES(?,?,?,?,?,?)",
            (
                ac.digest(token),
                uid,
                address,
                kind,
                json.dumps(permitted),
                now + (3600 if kind == "recover" else 172800),
            ),
        )
        ac.audit(u["id"], kind + "_issued", address)
        return {"token": token, "kind": kind, "expires_in": 3600 if kind == "recover" else 172800}

    @app.post("/api/workspace/admin/invitations/{iid}/cancel")
    async def cancel_invite(iid: int, request: Request):
        u = ac.current(request, True)
        db._exec("UPDATE account_tokens SET used=1 WHERE rowid=?", (iid,))
        ac.audit(u["id"], "invitation_cancelled", str(iid))
        return {"ok": True}

    @app.post("/api/workspace/admin/users/{uid}")
    async def update_user(uid: str, request: Request):
        actor = ac.current(request, True)
        target = ac.user(uid)
        if not target or target["role"] == "admin":
            raise HTTPException(400, "Owner account cannot be suspended here.")
        body = await read_json(request)
        if "sections" in body:
            db._exec(
                "UPDATE users SET sections=? WHERE id=?", (json.dumps(allowed_sections(body)), uid)
            )
        action = body.get("action")
        live = [g for g in rooms.values() if g.owner_id == uid and g.session["status"] == "running"]
        if action in ("suspend", "delete", "revoke"):
            if not (body.get("after_session") and live and action == "suspend"):
                ac.revoke_all(uid)
            if action != "revoke":
                if body.get("after_session") and live:
                    db._exec("UPDATE users SET suspend_after=1 WHERE id=?", (uid,))
                else:
                    db._exec("UPDATE users SET active=0,suspend_after=0 WHERE id=?", (uid,))
                    for g in live:
                        async with g.lock:
                            g._cancel_timers()
                            await g.finish_game()
                    if action == "delete":
                        db._exec(
                            "UPDATE teacher_sets SET owner_id=?,visibility='personal' WHERE owner_id=?",
                            (actor["id"], uid),
                        )
                        # Tombstone preserves attribution and prevents re-registration collisions.
                        db._exec("UPDATE users SET name=name || ' [removed]' WHERE id=?", (uid,))
        if action == "activate":
            db._exec("UPDATE users SET active=1,suspend_after=0 WHERE id=?", (uid,))
        for g in list(rooms.values()):
            if g.owner_id == uid and not (
                body.get("after_session") and live and action == "suspend"
            ):
                for ws in list(g.teachers):
                    await ws.close(code=1008)
        ac.audit(actor["id"], action or "permissions_updated", uid)
        return {"ok": True}

    @app.post("/api/workspace/admin/requests/{iid}")
    async def resolve(iid: int, request: Request):
        ac.current(request, True)
        body = await read_json(request)
        u = ac.current(request, True)
        status = body.get("status")
        if status not in ("approved", "declined", "needs_information", "resolved"):
            raise HTTPException(400, "Invalid request status.")
        rows = db._all("SELECT * FROM teacher_requests WHERE id=?", (iid,))
        if not rows:
            raise HTTPException(404, "Request not found.")
        r = rows[0]
        target = ac.user(r["owner_id"]) if status == "approved" else None
        with db._lock, db._conn:
            if status == "approved" and r["kind"] == "subject_access":
                if not target or r["title"] not in catalog.SECTIONS:
                    raise HTTPException(400, "Choose an existing subject.")
                db._conn.execute(
                    "UPDATE users SET sections=? WHERE id=?",
                    (json.dumps(sorted(set(target["sections"] + [r["title"]]))), target["id"]),
                )
            if status == "approved" and r["kind"] == "publish":
                already_approved = r["status"] == "approved"
                visibility = "shared" if already_approved else "personal"
                if not any(row["id"] == r["title"] for row in publication_sets(target, visibility)):
                    raise HTTPException(400, "The requested personal set is no longer available.")
                if not already_approved:
                    db._conn.execute(
                        "UPDATE teacher_sets SET visibility='shared' WHERE id=? AND owner_id=?",
                        (r["title"], r["owner_id"]),
                    )
            db._conn.execute(
                "UPDATE teacher_requests SET status=?,reply=? WHERE id=?",
                (status, str(body.get("reply", ""))[:4000], iid),
            )
        ac.audit(u["id"], "request_" + status, str(iid))
        return {"ok": True}

    @app.post("/api/workspace/rooms/{rid}/attendance")
    async def manual_attendance(rid: str, request: Request):
        u = ac.current(request)
        g = room_for(u, rid)
        body = await read_json(request)
        nick = body.get("nick")
        if nick not in g.by_nick or body.get("status") not in (
            "confirmed",
            "rejected",
            "needs_review",
        ):
            raise HTTPException(400, "Choose a participant and attendance status.")
        db._exec(
            "INSERT INTO attendance_checks(room,nick,status,reviewed_by,at) VALUES(?,?,?,?,?) ON CONFLICT(room,nick) DO UPDATE SET status=excluded.status,reviewed_by=excluded.reviewed_by,at=excluded.at",
            (rid, nick, body["status"], u["id"], int(time.time())),
        )
        g.mark_teacher_dirty()
        return {"ok": True}

    @app.get("/api/attendance/{rid}")
    async def attendance_options(rid: str):
        g = rooms.get(rid)
        if not g:
            raise HTTPException(404, "Room not found.")
        return {"enabled": bool(g.session.get("geo"))}

    @app.post("/api/attendance/{rid}")
    async def check_attendance(rid: str, request: Request):
        body = await read_json(request)
        g = rooms.get(rid)
        s = g.find_participant(str(body.get("nick", ""))) if g else None
        if not s or not secrets.compare_digest(str(body.get("resume", "")), s.get("resume", "!")):
            raise HTTPException(403, "Join the session first.")
        checks = db._all(
            "SELECT status,at FROM attendance_checks WHERE room=? AND nick=?", (rid, s["nick"])
        )
        if checks and checks[0]["status"] in ("confirmed", "rejected"):
            return {"status": checks[0]["status"]}
        if checks and int(time.time()) - checks[0]["at"] < 10:
            return {"status": checks[0]["status"]}
        if g.session["status"] == "finished":
            raise HTTPException(
                409, "Location confirmation is closed. Ask the teacher for manual review."
            )
        geo = g.session.get("geo")
        if not geo:
            return {"status": "not_required"}
        if body.get("unavailable"):
            status, d, accuracy = "needs_review", None, None
        else:
            lat, lon, accuracy = coordinates(body)
            timestamp = body.get("timestamp")
            if (
                type(timestamp) not in (int, float)
                or not math.isfinite(timestamp)
                or abs(time.time() * 1000 - timestamp) > 120000
            ):
                raise HTTPException(400, "Location is stale. Request a fresh reading.")
            d = distance((lat, lon), (geo["latitude"], geo["longitude"]))
            status = geo_status(d, geo["radius"], accuracy + geo["accuracy"])
        db._exec(
            "INSERT INTO attendance_checks(room,nick,status,distance,accuracy,at) VALUES(?,?,?,?,?,?) ON CONFLICT(room,nick) DO UPDATE SET status=excluded.status,distance=excluded.distance,accuracy=excluded.accuracy,at=excluded.at",
            (rid, s["nick"], status, d, accuracy, int(time.time())),
        )
        g.mark_teacher_dirty()
        return {
            "status": status,
            "distance": round(d) if d is not None else None,
            "accuracy": accuracy,
        }
