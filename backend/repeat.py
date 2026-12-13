"""Repeat planning for a saved session.

A finished session keeps a snapshot of the questions that were actually shown
(conditions, answer keys, checker fields). This module decides, for one account,
whether that snapshot may be launched again *exactly*, and what the fallback is.
It only reads history: the source report is never modified.
"""

import copy

import accounts as ac
import bank
import catalog
import db

TYPES = ("choice", "graph", "order", "sort", "blank")

# Reason -> (why an exact repeat is not offered, what the teacher can do instead).
REASONS = {
    "not_owner": (
        "Only the teacher who ran this session can relaunch its saved questions. "
        "Access to a shared report is read-only.",
        "Ask the session owner to run the repeat, or start the questions that are in your own library.",
    ),
    "no_snapshot": (
        "This session was saved before question snapshots were recorded, so its exact "
        "questions and answer keys are not available.",
        "Start the current library versions of the questions that are still available, "
        "or choose a set in the library.",
    ),
    "incomplete": (
        "The saved snapshot is incomplete or uses a question format this version cannot run.",
        "Start the current library versions of the questions that are still available, "
        "or upload the bank again.",
    ),
    "checker": (
        "The grading rules changed after this session, so the same answers could be marked differently.",
        "Start the current library versions of the questions; they are graded by the current rules.",
    ),
    "subject": (
        "You no longer have access to a subject used in this session.",
        "Request access to the subject, or start the questions still permitted to you.",
    ),
    "private": (
        "Some questions came from another teacher's set that is no longer shared with you.",
        "Ask the owner to share the set again, or start the questions still in your library.",
    ),
}


def clean(entry):
    """Snapshot entry as a runnable task: report-only fields removed."""
    return {k: copy.deepcopy(v) for k, v in entry.items() if k != "correctAnswer"}


def runnable(entry):
    """Whether the current engine can show and grade this recorded question."""
    if not isinstance(entry, dict) or entry.get("type") not in TYPES:
        return False
    if not all(isinstance(entry.get(k), str) and entry[k] for k in ("id", "title", "prompt")):
        return False
    try:
        task = clean(entry)
        bank.public_task(task)
        bank.answer_text(task)
        bank.run_check(task, {})
    except Exception:
        return False
    return True


def same_grading(entry):
    """The current checker derives the recorded correct answer from the recorded fields."""
    recorded = entry.get("correctAnswer")
    return recorded is None or recorded == bank.answer_text(clean(entry))


def foreign_private(u, entry):
    """A question from a personal set this account may not reuse (withdrawn or foreign)."""
    block = catalog.set_for(entry)
    if not block.startswith("personal-"):
        return False
    rows = db._all("SELECT owner_id, visibility FROM teacher_sets WHERE id=?", (block,))
    if not rows:
        return True  # the owner is unknown, so reuse cannot be shown to be permitted
    return rows[0]["owner_id"] != u["id"] and rows[0]["visibility"] != "shared"


def plan(u, sid):
    meta = db.get_session_metadata(sid) or {}
    owners = db._all("SELECT owner_id FROM session_owners WHERE session_id=?", (sid,))
    owner_id = owners[0]["owner_id"] if owners else None
    # A read-only grant (and an administrator looking at someone else's class) may view
    # the report, but private material is reused only by the account that ran it.
    may_reuse = owner_id == u["id"] or (owner_id is None and u["role"] == "admin")
    snapshot = meta.get("snapshot")
    recorded = isinstance(snapshot, list) and bool(snapshot)
    source = meta.get("origin") or meta.get("source") or "legacy"
    permitted = {t["id"]: t for t in ac.catalog_tasks(u)}
    sections = set(ac.sections(u))

    if recorded:
        entries = [e if isinstance(e, dict) else {} for e in snapshot]
    else:
        listed = meta.get("questions")
        if isinstance(listed, list) and listed:
            entries = [e for e in listed if isinstance(e, dict)]
        else:
            entries = [{"id": i} for i in db.history_task_ids(sid)]

    questions = []
    for entry in entries:
        qid = entry.get("id")
        now = permitted.get(qid) if isinstance(qid, str) else None
        usable = recorded and runnable(entry)
        problem = None
        if recorded:
            if not usable:
                problem = "unsupported"
            elif not same_grading(entry):
                problem = "checker"
            elif catalog.section_for(entry) not in sections:
                problem = "subject"
            elif source != "upload" and now is None and foreign_private(u, entry):
                problem = "private"
        version = catalog.version(entry) if usable else None
        if now is None:
            library = "one_time" if source == "upload" else "missing"
        elif version is None:
            library = "available"
        else:
            library = "same" if catalog.version(now) == version else "changed"
        shown = now or entry
        known = bool(shown.get("type"))
        questions.append(
            {
                "id": str(qid) if qid is not None else None,
                "title": shown.get("title") if not usable else entry["title"],
                "type": shown.get("type") if not usable else entry["type"],
                "section": catalog.section_for(shown) if known else None,
                "set": (
                    shown.get("setName")
                    or catalog.set_label(catalog.set_for(shown), catalog.section_for(shown))
                )
                if known
                else None,
                "version": version,
                "currentVersion": catalog.version(now) if now else None,
                "library": library,
                "problem": problem,
            }
        )

    problems = {q["problem"] for q in questions}
    checker = meta.get("checker")
    if not may_reuse:
        reason = "not_owner"
    elif not recorded:
        reason = "no_snapshot"
    elif "unsupported" in problems or (
        isinstance(meta.get("questions"), list)
        and [q.get("id") for q in meta["questions"] if isinstance(q, dict)]
        != [e.get("id") for e in entries]
    ):
        reason = "incomplete"
    elif "checker" in problems or (checker is not None and checker != bank.CHECKER_VERSION):
        reason = "checker"
    elif "subject" in problems:
        reason = "subject"
    elif "private" in problems:
        reason = "private"
    else:
        reason = None

    current_ids = list(dict.fromkeys(q["id"] for q in questions if q["id"] in permitted))
    title = meta.get("title") or f"Session #{sid}"
    return {
        "session": {"id": sid, "title": title},
        "title": title,
        "source": source,
        "repeatOf": meta.get("repeat_of"),
        "recorded": recorded,
        # Older snapshots carry no checker version: the questions and keys are exact,
        # while grading is whatever the current rules do with them.
        "checkerRecorded": checker is not None,
        "questions": questions,
        "exact": {
            "available": reason is None,
            "count": len(entries) if reason is None else 0,
            "reason": reason,
            "message": REASONS[reason][0] if reason else None,
            "next": REASONS[reason][1] if reason else None,
        },
        "current": {
            "available": bool(current_ids),
            "taskIds": current_ids,
            "count": len(current_ids),
            "missing": len(questions) - len(current_ids),
            "changed": sum(q["library"] == "changed" for q in questions),
        },
        "tasks": [clean(e) for e in entries] if reason is None else [],
    }


def public(planned):
    """The plan without the answer-bearing task bodies."""
    return {k: v for k, v in planned.items() if k not in ("tasks", "title")}
