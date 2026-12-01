"""Reject invalid one-session banks before they can affect a running class."""

import copy
import json
import sqlite3
import unittest
from pathlib import Path

import bank
import catalog
from import_bank import validate_tasks


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tasks = json.loads(
            (Path(__file__).parents[1] / "tools/fixtures/screenshot-bank.en.json").read_text()
        )

    def test_all_five_types_and_no_mutation_of_author_data(self):
        original = copy.deepcopy(self.tasks)
        self.tasks[-2].pop("expected")
        validated = validate_tasks(self.tasks)
        self.assertEqual(
            {t["type"] for t in validated}, {"choice", "graph", "order", "sort", "blank"}
        )
        self.assertEqual(validated[-2]["expected"], original[-2]["expected"])
        self.assertNotIn("expected", self.tasks[-2])

    def test_public_db_example_is_importable_and_gradeable(self):
        tasks = validate_tasks(
            json.loads(
                (Path(__file__).parents[1] / "frontend/examples/db-basics.ru.json").read_text()
            )
        )
        self.assertEqual(len(tasks), 20)
        self.assertEqual(len({t["id"] for t in tasks}), 20)
        self.assertEqual({t["section"] for t in tasks}, {"db"})
        self.assertEqual(sum(t["type"] == "choice" for t in tasks), 16)
        for task in tasks:
            with self.subTest(question=task["id"]):
                if task["type"] == "choice":
                    for i in range(len(task["options"])):
                        self.assertEqual(bank.run_check(task, {"choice": i}), i == task["answer"])
                else:
                    values = [b["answer"] for b in task["blanks"]]
                    self.assertTrue(bank.run_check(task, {"blanks": values}))
                    self.assertFalse(
                        bank.run_check(task, {"blanks": ["not the answer"] * len(values)})
                    )
                public = bank.public_task(task)
                self.assertNotIn("answer", public)
                self.assertTrue(all("answer" not in b for b in public.get("blanks", [])))

    def test_db_example_sql_answers_match_executed_queries(self):
        tasks = {
            t["id"].removeprefix("db-example-"): t
            for t in json.loads(
                (Path(__file__).parents[1] / "frontend/examples/db-basics.ru.json").read_text()
            )
        }
        with sqlite3.connect(":memory:") as con:
            con.executescript("""
                CREATE TABLE Students(id INTEGER, name TEXT, group_id INTEGER, email TEXT);
                INSERT INTO Students VALUES (1,'Анна',1,NULL),(2,'Борис',2,'b@example.org');
                CREATE TABLE Enrollments(id INTEGER PRIMARY KEY,student_id INTEGER,course TEXT);
                INSERT INTO Enrollments VALUES (10,1,'SQL'),(11,1,'Python'),(12,3,'Graphs');
                CREATE TABLE Scores(id INTEGER,score INTEGER);
                INSERT INTO Scores VALUES (1,10),(2,NULL),(3,20);
                CREATE TABLE Orders(id INTEGER,total INTEGER);
                INSERT INTO Orders VALUES (1,100),(2,300),(3,200);
            """)
            count = con.execute("SELECT COUNT(score) FROM Scores").fetchone()[0]
            self.assertEqual(str(count), tasks["count"]["options"][tasks["count"]["answer"]])
            joined = con.execute(
                "SELECT s.id,e.course FROM Students s INNER JOIN Enrollments e ON e.student_id=s.id"
            ).fetchall()
            self.assertEqual(
                str(len(joined)), tasks["inner-join"]["options"][tasks["inner-join"]["answer"]]
            )
            # The LEFT JOIN question explicitly uses its own one-enrollment dataset.
            con.execute("DELETE FROM Enrollments WHERE id <> 10")
            absent = con.execute(
                "SELECT s.id FROM Students s LEFT JOIN Enrollments e ON e.student_id=s.id WHERE e.id IS NULL"
            ).fetchall()
            self.assertEqual(absent, [(2,)])
            ordered = con.execute(
                "SELECT id FROM Orders ORDER BY total DESC,id ASC LIMIT 2"
            ).fetchall()
            self.assertEqual(
                [str(r[0]) for r in ordered], [b["answer"] for b in tasks["order-by"]["blanks"]]
            )
            filtered = con.execute(
                tasks["where"]["template"].replace("___", tasks["where"]["blanks"][0]["answer"])
            ).fetchall()
            self.assertEqual(filtered, [("Борис",)])
            con.execute("DELETE FROM Students")
            con.executemany(
                "INSERT INTO Students(id,group_id) VALUES (?,?)",
                [(i, 1) for i in range(10)] + [(i + 10, 2) for i in range(9)],
            )
            grouped = con.execute(
                tasks["having"]["template"].replace("___", tasks["having"]["blanks"][0]["answer"])
            ).fetchall()
            self.assertEqual(grouped, [(1, 10)])
            con.execute("DELETE FROM Students")
            con.executescript("INSERT INTO Students(id,email) VALUES (7,'old'),(8,'keep');")
            sql = tasks["update"]["template"]
            for blank in tasks["update"]["blanks"]:
                sql = sql.replace("___", blank["answer"], 1)
            con.execute(sql)
            self.assertEqual(
                con.execute("SELECT id,email FROM Students ORDER BY id").fetchall(),
                [(7, "new@example.org"), (8, "keep")],
            )

    def test_invalid_and_duplicate_tasks_are_rejected(self):
        for change in [
            {"answer": 999},
            {"level": True},
            {"section": "unknown"},
            {"figure": "<svg><script>alert(1)</script></svg>"},
            {"figure": '<svg><image href="https://example.org"/></svg>'},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_tasks([{**self.tasks[0], **change}])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validate_tasks([self.tasks[0], self.tasks[0]])
        with self.assertRaisesRegex(ValueError, "expected"):
            validate_tasks([{**self.tasks[-2], "expected": [1, 2, 3]}])
        with self.assertRaisesRegex(ValueError, "connected"):
            validate_tasks([{**self.tasks[4], "edges": [["A", "B"]]}])

    def test_legacy_sections_and_explicit_future_subjects(self):
        self.assertEqual(catalog.section_for({"block": "oop3"}), "oop")
        self.assertEqual(catalog.section_for({"block": "comb4"}), "graphs")
        self.assertEqual(catalog.section_for({"id": "c1_sort_bubble", "block": "comb1"}), "graphs")
        self.assertEqual(catalog.section_for({"topic": "asd"}), "algorithms")
        self.assertEqual(catalog.section_for({"section": "db"}), "db")
        self.assertEqual(catalog.section_for({"section": "nn"}), "nn")
