"""Выгрузка сохранённого отчёта сессии: CSV и XLSX.

Данные берутся из уже собранного отчёта (то же, что видит преподаватель), поэтому
права владения/чтения проверяет вызывающий маршрут. Ничего не пересчитывается:
баллы и места копируются как сохранены, отсутствующие значения остаются пустыми.
"""

from __future__ import annotations

import csv
import io

# Правило допуска совпадает с таблицей GRADING_RULES во frontend/workspace.js.
RULES = {
    "all": None,
    "manual": ("confirmed",),
    "manual_or_zone": ("confirmed", "in_zone"),
}
RULE_LABELS = {
    "all": "All participants",
    "manual": "Manual confirmation only",
    "manual_or_zone": "Manual confirmation or confident in-zone",
}
DATASETS = ("results", "answers", "events", "attendance")
SHEET_NAMES = {
    "results": "Results",
    "answers": "Answers",
    "events": "Events",
    "attendance": "Attendance",
}
CELL_LIMIT = 32000  # Excel хранит не больше 32767 символов в ячейке
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n")


def safe_cell(value):
    """Строки, которые таблица может принять за формулу, превращаются в текст.

    Числа и пустые значения не трогаем; пробелы в начале не скрывают формулу.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if not isinstance(value, str):
        return value
    text = "".join(ch for ch in value if ch == "\t" or ch == "\n" or ch == "\r" or ch >= " ")
    text = text.replace("\x7f", "")
    if text.lstrip("  ").startswith(_FORMULA_START):
        text = "'" + text
    return text[:CELL_LIMIT]


def _seconds(ms):
    return "" if ms is None else round(ms / 1000, 3)


def _rule_filter(report, rule):
    """(status по нику, множество допущенных или None для «все»)."""
    allowed = RULES[rule]
    checks = {c["nick"]: c["status"] for c in report.get("checks") or []}

    def status(nick):
        return checks.get(nick) or "not_checked"

    if allowed is None:
        return status, None
    nicks = {
        r["nick"]
        for key in ("results", "participants", "answers", "events")
        for r in report.get(key) or []
    }
    return status, {n for n in nicks if status(n) in allowed}


def build_datasets(report, rule="all"):
    """Четыре набора строк (первая строка — заголовки) из отчёта workspace."""
    if rule not in RULES:
        raise ValueError("Unknown eligibility rule")
    status, eligible = _rule_filter(report, rule)

    def keep(nick):
        return eligible is None or nick in eligible

    rule_label = RULE_LABELS[rule]
    results = [
        [
            "Rank",
            "Student",
            "Score",
            "Base points",
            "Multiplier",
            "Attendance",
            "Eligible for grading",
            "Grading rank",
            "Eligibility rule",
        ]
    ]
    grading_rank = 0
    for r in report.get("results") or []:
        nick = r["nick"]
        if not keep(nick):
            continue
        ok = eligible is None or nick in eligible
        if eligible is not None:
            grading_rank += 1
        results.append(
            [
                r.get("place"),
                nick,
                r.get("total"),
                r.get("base_points"),
                r.get("multiplier"),
                status(nick),
                ok if eligible is not None else "",
                grading_rank if eligible is not None else "",
                rule_label,
            ]
        )

    questions = [q for q in report.get("questions") or [] if q.get("id")]
    known = {q["id"] for q in questions}
    # Ответы на вопросы вне снимка (старые сессии) не теряем, но метаданных не выдумываем.
    extra = []
    for a in report.get("answers") or []:
        if a["task_id"] not in known and a["task_id"] not in extra:
            extra.append(a["task_id"])
    columns = [(q["id"], q) for q in questions] + [(t, None) for t in extra]
    by_key = {}
    for a in report.get("answers") or []:
        by_key.setdefault((a["nick"], a["task_id"]), a)  # первая попытка, как в отчёте

    students = []
    for key in ("results", "participants", "answers"):
        for r in report.get(key) or []:
            if r["nick"] not in students:
                students.append(r["nick"])

    answers = [
        [
            "Student",
            "Question #",
            "Question ID",
            "Question",
            "Prompt",
            "Type",
            "Answer",
            "Correct answer",
            "Result",
            "Time, s",
            "Points",
            "Attendance",
        ]
    ]
    for nick in students:
        if not keep(nick):
            continue
        for index, (task_id, q) in enumerate(columns, 1):
            a = by_key.get((nick, task_id))
            if a is None and q is None:
                continue
            if a is None:
                outcome = "no answer"
            elif a.get("correct") is None:
                outcome = ""
            else:
                outcome = "correct" if a["correct"] else "incorrect"
            answers.append(
                [
                    nick,
                    index,
                    task_id,
                    (q or {}).get("title"),
                    (q or {}).get("prompt"),
                    (q or {}).get("type"),
                    a.get("answer_text") if a else None,
                    (q or {}).get("correctAnswer"),
                    outcome,
                    _seconds(a.get("duration_ms")) if a else "",
                    a.get("points") if a else None,
                    status(nick),
                ]
            )

    events = [["Student", "Event", "Time", "Attendance"]]
    for e in report.get("events") or []:
        if keep(e["nick"]):
            events.append([e["nick"], e.get("kind"), e.get("at"), status(e["nick"])])

    attendance = [["Student", "Joined at", "Attendance", "In results"]]
    joined = {}
    for p in report.get("participants") or []:
        joined.setdefault(p["nick"], p.get("joined_at"))
    ranked = {r["nick"] for r in report.get("results") or []}
    for nick in students:
        if keep(nick):
            attendance.append([nick, joined.get(nick), status(nick), nick in ranked])

    return {
        "results": results,
        "answers": answers,
        "events": events,
        "attendance": attendance,
    }


def to_csv(rows):
    """CSV в UTF-8 с BOM (Excel иначе портит кириллицу), все поля в кавычках."""
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    return ("﻿" + out.getvalue()).encode("utf-8")


def to_xlsx(datasets):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    wb = Workbook()
    wb.remove(wb.active)
    bold = Font(bold=True)
    for key in DATASETS:
        ws = wb.create_sheet(title=SHEET_NAMES[key])
        widths: dict[int, int] = {}
        for ri, row in enumerate(datasets[key], 1):
            for ci, raw in enumerate(row, 1):
                value = safe_cell(raw)
                cell = ws.cell(row=ri, column=ci)
                cell.value = value
                if isinstance(value, str):
                    cell.data_type = "s"  # никогда не формула, даже если openpyxl так решит
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
                if ri == 1:
                    cell.font = bold
                widths[ci] = max(widths.get(ci, 8), min(len(str(value)), 60))
        for ci, width in widths.items():
            ws.column_dimensions[ws.cell(row=1, column=ci).column_letter].width = width + 2
        ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
