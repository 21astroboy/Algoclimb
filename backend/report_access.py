"""Report read grants: who may read a saved report, who granted it, since when and until when.

Three rights stay separate:
* subject access (users.sections) is set only by an administrator;
* report reading (session_readers) is managed here by the report owner or an administrator;
* room control always stays with the room owner and is never granted here.

A grant term is unrelated to the 24-hour developer API key lifetime.
"""

import json
import time
from datetime import datetime, timezone

from fastapi import HTTPException

import accounts as ac
import db

MAX_TERM = 366 * 86400
GRANTED = "session_read_access_granted"
REVOKED = "session_read_access_revoked"
_UNTIL = ":until="
_ISO = "%Y-%m-%dT%H:%M:%SZ"

_ROWS = """
SELECT r.session_id, r.email, r.sections, r.granted_at, r.expires_at,
       t.id AS user_id, t.name, t.active, t.role, t.sections AS user_sections,
       g.name AS granted_by_name,
       EXISTS (SELECT 1 FROM account_tokens k WHERE k.email=r.email AND k.kind='invite'
               AND k.used=0 AND k.expires>?) AS invited
FROM session_readers r
LEFT JOIN users t ON t.email=r.email
LEFT JOIN users g ON g.id=r.granted_by
"""


def can_manage(u, sid):
    """Administrators manage every report; a teacher only an owned report with current subject
    access. A recipient of a read grant never manages (and so cannot share further)."""
    if u["role"] == "admin":
        return True
    owners = db._all("SELECT owner_id FROM session_owners WHERE session_id=?", (sid,))
    if not owners or owners[0]["owner_id"] != u["id"]:
        return False
    try:
        ac.own_session(u, sid)
    except HTTPException:
        return False
    return True


def require_manager(u, sid):
    if not db.history_session(sid):
        raise HTTPException(404, "Session not found.")
    if can_manage(u, sid):
        return
    # Strangers get the same 404 as for a missing report; readers learn only that they cannot manage.
    ac.own_session(u, sid)
    raise HTTPException(403, "Only the report owner or an administrator manages report access.")


def expiry(body):
    """Optional end of the grant as Unix seconds; None keeps it open-ended."""
    value = body.get("expires_at")
    if value is None:
        return None
    now = int(time.time())
    if type(value) is not int or not now < value <= now + MAX_TERM:
        raise HTTPException(
            400, "Choose an access end date within the next year, or leave it empty."
        )
    return value


def _public(row, now):
    grant_sections = json.loads(row["sections"])
    required = (db.get_session_metadata(row["session_id"]) or {}).get("sections") or grant_sections
    if row["expires_at"] is not None and row["expires_at"] <= now:
        state = "expired"
    elif row["user_id"] is None:
        state = "pending" if row["invited"] else "invitation_unavailable"
    elif not row["active"]:
        state = "suspended"
    elif row["role"] != "admin" and not set(required).issubset(json.loads(row["user_sections"])):
        state = "subject_access_revoked"
    else:
        state = "active"
    return {
        "session_id": row["session_id"],
        "email": row["email"],
        "name": row["name"] or "",
        "activated": row["user_id"] is not None,
        "sections": grant_sections,
        "granted_by_name": row["granted_by_name"] or "",
        "granted_at": row["granted_at"],
        "expires_at": row["expires_at"],
        "state": state,
    }


def recipients(sid):
    now = int(time.time())
    rows = db._all(_ROWS + " WHERE r.session_id=? ORDER BY r.granted_at DESC, r.email", (now, sid))
    return [_public(row, now) for row in rows]


def all_recipients(limit=200):
    """Administrator overview across reports; never includes invitation or key secrets."""
    now = int(time.time())
    rows = db._all(
        _ROWS + " ORDER BY r.session_id DESC, r.granted_at DESC, r.email LIMIT ?", (now, limit)
    )
    items = []
    for row in rows:
        item = _public(row, now)
        item["session_title"] = (db.get_session_metadata(row["session_id"]) or {}).get("title", "")
        items.append(item)
    return items


def history(sid, limit=100):
    """Grant/revoke audit entries of one report, newest first."""
    prefix = f"{sid}:"
    rows = db._all(
        "SELECT a.action, a.target, a.at, u.name AS actor_name FROM account_audit a "
        "LEFT JOIN users u ON u.id=a.actor "
        "WHERE a.action IN (?,?) AND substr(a.target,1,?)=? ORDER BY a.id DESC LIMIT ?",
        (GRANTED, REVOKED, len(prefix), prefix, limit),
    )
    items = []
    for row in rows:
        address, _, until = row["target"][len(prefix) :].partition(_UNTIL)
        expires = None
        if until:
            try:
                parsed = datetime.strptime(until, _ISO).replace(tzinfo=timezone.utc)
                expires = int(parsed.timestamp())
            except ValueError:
                pass
        items.append(
            {
                "at": row["at"],
                "action": "granted" if row["action"] == GRANTED else "revoked",
                "email": address,
                "expires_at": expires,
                "actor_name": row["actor_name"] or "",
            }
        )
    return items


def grant(u, sid, address, permitted, expires):
    if not permitted:
        raise HTTPException(400, "Specify the report's subject sections.")
    meta = db.get_session_metadata(sid) or {}
    required = meta.get("sections", [])
    if required and not set(required).issubset(permitted):
        raise HTTPException(400, "The session contains additional subject sections.")
    now = int(time.time())
    targets = db._all(
        "SELECT sections FROM users WHERE email=? AND active=1 UNION ALL SELECT sections FROM account_tokens WHERE email=? AND kind='invite' AND used=0 AND expires>?",
        (address, address, now),
    )
    if not targets or not any(set(permitted).issubset(json.loads(t["sections"])) for t in targets):
        raise HTTPException(400, "Invite the teacher with the required subject access first.")
    db._exec(
        "INSERT INTO session_readers(session_id,email,sections,granted_by,granted_at,expires_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(session_id,email) DO UPDATE SET "
        "sections=excluded.sections,granted_by=excluded.granted_by,"
        "granted_at=excluded.granted_at,expires_at=excluded.expires_at",
        (sid, address, json.dumps(permitted), u["id"], now, expires),
    )
    until = (
        _UNTIL + datetime.fromtimestamp(expires, timezone.utc).strftime(_ISO) if expires else ""
    )
    ac.audit(u["id"], GRANTED, f"{sid}:{address}{until}")


def revoke(u, sid, address):
    """Remove one grant row; the audit keeps who granted and who revoked it."""
    removed = db._exec(
        "DELETE FROM session_readers WHERE session_id=? AND email=?", (sid, address)
    ).rowcount
    if removed:
        ac.audit(u["id"], REVOKED, f"{sid}:{address}")
    return bool(removed)
