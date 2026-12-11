"""Report export: datasets, formula-injection guard, attendance filter and access rules."""

import csv
import io
import secrets
import unittest

from fastapi.testclient import TestClient

import accounts
import db
import export_report
import main

EVIL = [
    "=1+1",
    "+7",
    "-2",
    "@SUM(A1)",
    "\t=x",
    "\r=x",
    '  =HYPERLINK("http://x")',
    'He said "hi"\nline2',
    "Анастасия Константиновна Воронцова-Белозерская-Старицкая " * 3,
]


def report_fixture():
    return {
        "questions": [
            {
                "id": "q1",
                "title": "=Title",
                "prompt": "P1",
                "type": "choice",
                "correctAnswer": "@right",
            },
            {"id": "q2", "title": "T2", "prompt": "P2", "type": "blank", "correctAnswer": "42"},
        ],
        "results": [
            {"nick": "Ада", "total": 90, "place": 1, "base_points": 80, "multiplier": 1.1},
            {"nick": "=Bo", "total": 10, "place": 2, "base_points": 10, "multiplier": 1.0},
        ],
        "participants": [{"nick": "Ада", "joined_at": "t0"}, {"nick": "=Bo", "joined_at": "t1"}],
        "answers": [
            {
                "nick": "Ада",
                "task_id": "q1",
                "correct": 1,
                "duration_ms": 1500,
                "answer_text": "-1",
                "points": 80,
            },
            # Legacy row: no text, no points, outcome unknown.
            {
                "nick": "=Bo",
                "task_id": "q1",
                "correct": None,
                "duration_ms": None,
                "answer_text": None,
                "points": None,
            },
            {
                "nick": "=Bo",
                "task_id": "gone",
                "correct": 0,
                "duration_ms": 2000,
                "answer_text": "x",
                "points": 0,
            },
        ],
        "events": [{"nick": "Ада", "kind": "tableave", "at": "t2"}],
        "checks": [{"nick": "Ада", "status": "confirmed"}],
    }


class ExportUnitTests(unittest.TestCase):
    def test_safe_cell_neutralizes_formulas_but_keeps_numbers_and_text(self):
        for value in EVIL[:7]:
            self.assertTrue(export_report.safe_cell(value).startswith("'"), repr(value))
        self.assertEqual(export_report.safe_cell(5), 5)
        self.assertEqual(export_report.safe_cell(None), "")
        self.assertEqual(export_report.safe_cell("Ада"), "Ада")
        self.assertEqual(export_report.safe_cell("a=b"), "a=b")
        self.assertEqual(export_report.safe_cell("x\x00y\x07"), "xy")

    def test_answers_dataset_marks_missing_data_instead_of_wrong(self):
        sets = export_report.build_datasets(report_fixture())
        head, *rows = sets["answers"]
        col = {name: i for i, name in enumerate(head)}
        by = {(r[col["Student"]], r[col["Question ID"]]): r for r in rows}
        ada = by[("Ада", "q1")]
        self.assertEqual(ada[col["Result"]], "correct")
        self.assertEqual(ada[col["Answer"]], "-1")
        self.assertEqual(ada[col["Correct answer"]], "@right")
        self.assertEqual(ada[col["Time, s"]], 1.5)
        self.assertEqual(ada[col["Points"]], 80)
        self.assertEqual(ada[col["Attendance"]], "confirmed")
        # No row for the question: reported as not answered, not as a wrong answer.
        self.assertEqual(by[("Ада", "q2")][col["Result"]], "no answer")
        legacy = by[("=Bo", "q1")]
        self.assertEqual(legacy[col["Result"]], "")
        self.assertIsNone(legacy[col["Answer"]])
        self.assertIsNone(legacy[col["Points"]])
        self.assertEqual(legacy[col["Time, s"]], "")
        self.assertEqual(legacy[col["Attendance"]], "not_checked")
        # An answer outside the snapshot is kept without invented question data.
        gone = by[("=Bo", "gone")]
        self.assertEqual(gone[col["Result"]], "incorrect")
        self.assertIsNone(gone[col["Correct answer"]])
        self.assertNotIn(("Ада", "gone"), by)

    def test_rule_filters_every_dataset_and_ranks_only_eligible(self):
        sets = export_report.build_datasets(report_fixture(), "manual")
        self.assertEqual([r[1] for r in sets["results"][1:]], ["Ада"])
        self.assertEqual(sets["results"][1][7], 1)
        self.assertEqual({r[0] for r in sets["answers"][1:]}, {"Ада"})
        self.assertEqual([r[0] for r in sets["attendance"][1:]], ["Ада"])
        everyone = export_report.build_datasets(report_fixture())
        self.assertEqual([r[1] for r in everyone["results"][1:]], ["Ада", "=Bo"])
        # The saved score and place are copied, never recomputed.
        self.assertEqual([r[0:3] for r in sets["results"][1:]], [[1, "Ада", 90]])
        with self.assertRaises(ValueError):
            export_report.build_datasets(report_fixture(), "bogus")

    def test_csv_has_bom_cyrillic_and_escapes_formulas_quotes_newlines(self):
        raw = export_report.to_csv([["Student", "Answer"], ["Ада", EVIL[0]], ["x", EVIL[7]]])
        self.assertTrue(raw.startswith("﻿".encode()))
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(rows[1], ["Ада", "'=1+1"])
        self.assertEqual(rows[2][1], EVIL[7])

    def test_xlsx_sheets_headers_and_no_live_formulas(self):
        from openpyxl import load_workbook

        sets = export_report.build_datasets(report_fixture())
        for rows in sets.values():
            rows.append(EVIL)
        wb = load_workbook(io.BytesIO(export_report.to_xlsx(sets)))
        self.assertEqual(wb.sheetnames, ["Results", "Answers", "Events", "Attendance"])
        self.assertEqual(wb["Results"]["B1"].value, "Student")
        for ws in wb:
            last = [c.value for c in ws[ws.max_row]]
            self.assertEqual(last[0], "'=1+1")
            for row in ws.iter_rows():
                for cell in row:
                    self.assertNotEqual(cell.data_type, "f", (ws.title, cell.coordinate))
        # A long Cyrillic full name survives intact (only the formula guard may prefix it).
        self.assertEqual(wb["Results"].cell(row=wb["Results"].max_row, column=9).value, EVIL[8])


class ExportEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)
        cls.password = "test-only-long-password"
        cls.uid = secrets.token_hex(12)
        cls.email = cls.uid + "@example.org"
        db._exec(
            "INSERT INTO users(id,email,name,subject,password,role,sections) VALUES(?,?,?,?,?,'admin','[]')",
            (cls.uid, cls.email, "Test Owner", "Graphs", accounts.password_hash(cls.password)),
        )
        cls.client.post(
            "/api/workspace/login", json={"email": cls.email, "password": cls.password}
        ).raise_for_status()
        cls.teachers = []

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        for uid in [cls.uid, *cls.teachers]:
            accounts.revoke_all(uid)
            for table, col in (
                ("users", "id"),
                ("account_tokens", "user_id"),
                ("session_owners", "owner_id"),
            ):
                db._exec(f"DELETE FROM {table} WHERE {col}=?", (uid,))

    def teacher(self):
        address = secrets.token_hex(8) + "@example.org"
        token = self.client.post(
            "/api/workspace/admin/invite", json={"email": address, "sections": ["oop"]}
        ).json()["token"]
        client = TestClient(main.app)
        r = client.post(
            "/api/workspace/activate",
            json={"token": token, "name": "T", "subject": "OOP", "password": self.password},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.teachers.append(r.json()["id"])
        self.addCleanup(client.close)
        return client, r.json()

    def make_session(self, owner_id):
        room = "export-" + secrets.token_hex(6)
        snapshot = [
            {
                "id": "q1",
                "title": "Q one",
                "prompt": "Pick",
                "type": "choice",
                "correctAnswer": "Right",
            }
        ]
        sid = db.create_session(
            1, {"title": "Экспорт", "sections": ["oop"], "questions": [], "snapshot": snapshot}
        )
        for table, col in (
            ("results", "session_id"),
            ("attendance", "session_id"),
            ("answers", "session_id"),
            ("events", "session_id"),
            ("session_readers", "session_id"),
            ("session_owners", "session_id"),
            ("session_metadata", "session_id"),
            ("sessions", "id"),
        ):
            self.addCleanup(db._exec, f"DELETE FROM {table} WHERE {col}=?", (sid,))
        self.addCleanup(db._exec, "DELETE FROM attendance_checks WHERE room=?", (room,))
        db._exec("INSERT INTO session_owners VALUES(?,?,?)", (sid, owner_id, room))
        for nick in ("Ада", "=Bo"):
            db.record_attendance(sid, nick, "", "127.0.0.1")
        db.record_answer(sid, "Ада", "q1", True, 2500)
        db._exec("UPDATE answers SET answer_text=?,points=? WHERE session_id=?", ("Right", 70, sid))
        db.record_event(sid, "Ада", "tableave")
        db.finish_session(sid, [{"nick": "Ада", "score": 70}, {"nick": "=Bo", "score": 0}])
        db._exec(
            "INSERT INTO attendance_checks(room,nick,status,at) VALUES(?,?,?,?)",
            (room, "Ада", "confirmed", 1),
        )
        return sid

    def test_owner_exports_xlsx_and_csv_but_other_teacher_gets_404(self):
        from openpyxl import load_workbook

        owner, owner_user = self.teacher()
        stranger, _ = self.teacher()
        sid = self.make_session(owner_user["id"])
        url = f"/api/workspace/sessions/{sid}/export"

        book = owner.get(url, params={"format": "xlsx"})
        self.assertEqual(book.status_code, 200, book.text)
        self.assertIn("spreadsheetml", book.headers["content-type"])
        wb = load_workbook(io.BytesIO(book.content))
        self.assertEqual(wb.sheetnames, ["Results", "Answers", "Events", "Attendance"])
        answers = [[c.value for c in row] for row in wb["Answers"].iter_rows()]
        self.assertEqual(answers[1][6:11], ["Right", "Right", "correct", 2.5, 70])
        results = [[c.value for c in row] for row in wb["Results"].iter_rows()]
        self.assertEqual([r[1] for r in results[1:]], ["Ада", "'=Bo"])

        plain = owner.get(url, params={"format": "csv", "dataset": "answers", "rule": "manual"})
        self.assertEqual(plain.status_code, 200)
        self.assertIn("text/csv", plain.headers["content-type"])
        rows = list(csv.reader(io.StringIO(plain.content.decode("utf-8-sig"))))
        self.assertEqual([r[0] for r in rows[1:]], ["Ада"])  # "=Bo" is not confirmed

        for params in (
            {"format": "csv"},  # a CSV needs one dataset
            {"format": "csv", "dataset": "nope"},
            {"format": "pdf"},
            {"format": "xlsx", "rule": "weird"},
        ):
            self.assertEqual(owner.get(url, params=params).status_code, 400, params)
        self.assertEqual(stranger.get(url, params={"format": "xlsx"}).status_code, 404)
        anonymous = TestClient(main.app)
        self.addCleanup(anonymous.close)
        self.assertIn(anonymous.get(url).status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
