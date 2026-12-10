"""Account isolation, one-use recovery and location attendance regressions."""

import asyncio
import copy
import secrets
import time
import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

import accounts
import db
import main
import workspace


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)
        cls.password = "test-only-long-password"
        cls.uid = secrets.token_hex(12)
        db._exec(
            "INSERT INTO users(id,email,name,subject,password,role,sections) VALUES(?,?,?,?,?,'admin','[]')",
            (
                cls.uid,
                cls.uid + "@example.org",
                "Test Owner",
                "Graphs",
                accounts.password_hash(cls.password),
            ),
        )
        cls.client.post(
            "/api/workspace/login",
            json={"email": cls.uid + "@example.org", "password": cls.password},
        ).raise_for_status()
        cls.teachers = []

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        ids = [cls.uid, *cls.teachers]
        for uid in ids:
            accounts.revoke_all(uid)
            for table, col in (
                ("users", "id"),
                ("account_tokens", "user_id"),
                ("teacher_sets", "owner_id"),
                ("session_owners", "owner_id"),
                ("teacher_requests", "owner_id"),
                ("room_owners", "owner_id"),
            ):
                db._exec(f"DELETE FROM {table} WHERE {col}=?", (uid,))
        for rid, g in list(main.rooms.items()):
            if g.owner_id in ids:
                main.rooms.pop(rid)
                g.snapshot_file.unlink(missing_ok=True)

    def teacher(self, sections=None):
        address = secrets.token_hex(8) + "@example.org"
        token = self.client.post(
            "/api/workspace/admin/invite",
            json={"email": address, "sections": sections or ["graphs"]},
        ).json()["token"]
        client = TestClient(main.app)
        r = client.post(
            "/api/workspace/activate",
            json={
                "token": token,
                "name": "Teacher",
                "subject": "Graphs",
                "password": self.password,
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.teachers.append(r.json()["id"])
        self.addCleanup(client.close)
        return client, r.json(), token

    def setUp(self):
        # Every TestClient shares one synthetic address across test methods.
        workspace._ATTEMPTS.clear()

    def test_owner_can_sign_in_with_username_without_email(self):
        alias = "owner-" + secrets.token_hex(8)
        db._exec("UPDATE users SET email=? WHERE id=?", (alias, self.uid))
        try:
            client = TestClient(main.app)
            self.addCleanup(client.close)
            r = client.post(
                "/api/workspace/login", json={"email": alias, "password": self.password}
            )
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["id"], self.uid)
        finally:
            db._exec("UPDATE users SET email=? WHERE id=?", (self.uid + "@example.org", self.uid))

    def test_request_targets_and_publication_rechecks(self):
        teacher, owner, _ = self.teacher(["oop"])
        other_teacher, other, _ = self.teacher(["oop"])
        path = "/api/workspace/requests"
        set_ids = {}
        for key, uid, section, visibility in (
            ("week", owner["id"], "oop", "personal"),
            ("legacy", owner["id"], "oop", "personal"),
            ("revoked", owner["id"], "oop", "personal"),
            ("transferred", owner["id"], "oop", "personal"),
            ("foreign", other["id"], "oop", "personal"),
            ("restricted", owner["id"], "graphs", "personal"),
            ("shared", owner["id"], "oop", "shared"),
        ):
            sid = set_ids[key] = "personal-" + secrets.token_hex(8)
            db._exec(
                "INSERT INTO teacher_sets VALUES(?,?,?,?,?,?)",
                (sid, uid, section, "Week 2", "[]", visibility),
            )

        options = teacher.get(path + "/options").json()
        self.assertEqual(options["sections"]["graphs"], "Graphs")
        self.assertEqual(
            {s["id"] for s in options["sets"]},
            {set_ids[key] for key in ("week", "legacy", "revoked", "transferred")},
        )
        self.assertTrue(all(set(s) == {"id", "section", "title"} for s in options["sets"]))

        def submit(kind, **target):
            return teacher.post(path, json={"kind": kind, "message": "Please review", **target})

        self.assertEqual(submit("subject_access", section_id="unknown").status_code, 400)
        submit("subject_access", section_id="graphs").raise_for_status()
        for key in ("foreign", "restricted", "shared"):
            self.assertEqual(submit("publish", set_id=set_ids[key]).status_code, 400)
        for key in ("week", "revoked", "transferred"):
            submit("publish", set_id=set_ids[key]).raise_for_status()
        db._exec(
            "INSERT INTO teacher_requests(owner_id,kind,title,message,created) VALUES(?,?,?,?,?)",
            (owner["id"], "publish", set_ids["legacy"], "Legacy request", 0),
        )
        db._exec(
            "INSERT INTO teacher_requests(owner_id,kind,title,message,created) VALUES(?,?,?,?,?)",
            (owner["id"], "publish", set_ids["shared"], "Legacy request for shared set", 0),
        )
        db._exec(
            "INSERT INTO teacher_requests(owner_id,kind,title,message,created) VALUES(?,?,?,?,?)",
            (owner["id"], "subject_access", "nn", "Legacy subject request", 0),
        )

        rows = {r["title"]: r for r in self.client.get(path).json() if r["owner_id"] == owner["id"]}
        self.assertEqual(rows["graphs"]["target_label"], "Graphs")
        self.assertEqual(rows["nn"]["target_label"], "NN")
        self.assertEqual(rows[set_ids["week"]]["target_label"], "OOP · Week 2")
        self.assertEqual(rows[set_ids["legacy"]]["target_label"], "OOP · Week 2")
        self.assertEqual(other_teacher.get(path).json(), [])

        def approve(title, reply=""):
            request_id = rows[title]["id"]
            return self.client.post(
                f"/api/workspace/admin/requests/{request_id}",
                json={"status": "approved", "reply": reply},
            )

        approve("nn").raise_for_status()
        self.assertIn("nn", accounts.user(owner["id"])["sections"])
        week = set_ids["week"]
        approve(week, "Approved").raise_for_status()
        approve(week, "Approved").raise_for_status()
        approve(week, "Updated reply").raise_for_status()
        approve(set_ids["legacy"]).raise_for_status()
        self.assertEqual(approve(set_ids["shared"]).status_code, 400)
        db._exec("UPDATE teacher_sets SET owner_id=? WHERE id=?", (other["id"], set_ids["legacy"]))
        self.assertEqual(approve(set_ids["legacy"], "After transfer").status_code, 400)
        db._exec(
            "UPDATE teacher_sets SET owner_id=? WHERE id=?", (other["id"], set_ids["transferred"])
        )
        self.assertEqual(approve(set_ids["transferred"]).status_code, 400)
        transferred_request = rows[set_ids["transferred"]]["id"]
        admin_row = next(r for r in self.client.get(path).json() if r["id"] == transferred_request)
        teacher_row = next(r for r in teacher.get(path).json() if r["id"] == transferred_request)
        self.assertEqual(admin_row["target_label"], "OOP · Week 2")
        self.assertEqual(teacher_row["target_label"], set_ids["transferred"])
        db._exec("UPDATE users SET sections='[]' WHERE id=?", (owner["id"],))
        self.assertEqual(approve(set_ids["revoked"]).status_code, 400)
        self.assertEqual(approve(week, "After revocation").status_code, 400)
        self.assertEqual(teacher.get(path + "/options").json()["sets"], [])
        requests = {r["title"]: r for r in teacher.get(path).json()}
        self.assertEqual(requests[week]["reply"], "Updated reply")
        self.assertEqual(requests[set_ids["legacy"]]["reply"], "")
        for key, status, visibility in (
            ("week", "approved", "shared"),
            ("legacy", "approved", "shared"),
            ("transferred", "pending", "personal"),
            ("revoked", "pending", "personal"),
            ("shared", "pending", "shared"),
        ):
            sid = set_ids[key]
            self.assertEqual(requests[sid]["status"], status)
            self.assertEqual(
                db._all("SELECT visibility FROM teacher_sets WHERE id=?", (sid,))[0]["visibility"],
                visibility,
            )

    def test_read_only_report_grant_can_precede_invitation_activation(self):
        address = secrets.token_hex(8) + "@example.org"
        token = self.client.post(
            "/api/workspace/admin/invite", json={"email": address, "sections": ["oop"]}
        ).json()["token"]
        sid = db.create_session(1, {"title": "Shared OOP", "sections": ["oop"], "questions": []})
        self.addCleanup(db._exec, "DELETE FROM sessions WHERE id=?", (sid,))
        self.addCleanup(db._exec, "DELETE FROM session_readers WHERE session_id=?", (sid,))
        granted = self.client.post(
            f"/api/workspace/admin/sessions/{sid}/access",
            json={"email": address, "sections": ["oop"]},
        )
        self.assertEqual(granted.status_code, 200, granted.text)
        c = TestClient(main.app)
        self.addCleanup(c.close)
        activated = c.post(
            "/api/workspace/activate",
            json={"token": token, "name": "Reader", "subject": "OOP", "password": self.password},
        )
        self.assertEqual(activated.status_code, 200)
        uid = activated.json()["id"]
        self.teachers.append(uid)
        self.assertEqual(c.get(f"/api/workspace/sessions/{sid}").status_code, 200)
        self.assertIn(sid, [r["id"] for r in c.get("/api/workspace/sessions").json()])
        other, _, _ = self.teacher(["oop"])
        self.assertEqual(other.get(f"/api/workspace/sessions/{sid}").status_code, 404)
        self.assertEqual(
            c.post(
                f"/api/workspace/admin/sessions/{sid}/access",
                json={"email": address, "sections": ["oop"]},
            ).status_code,
            403,
        )
        key = c.post("/api/workspace/keys", json={"name": "Shared report"}).json()["token"]
        headers = {"Authorization": "Bearer " + key}
        self.assertEqual(c.get(f"/api/v1/sessions/{sid}", headers=headers).status_code, 200)
        self.assertIn(
            sid, [r["id"] for r in c.get("/api/v1/sessions", headers=headers).json()["items"]]
        )
        self.client.post(
            "/api/workspace/admin/users/" + uid, json={"sections": []}
        ).raise_for_status()
        self.assertEqual(c.get(f"/api/workspace/sessions/{sid}").status_code, 403)
        self.client.post(
            "/api/workspace/admin/users/" + uid, json={"sections": ["oop"]}
        ).raise_for_status()
        self.client.post(
            f"/api/workspace/admin/sessions/{sid}/access",
            json={"email": address, "action": "revoke"},
        ).raise_for_status()
        self.assertEqual(c.get(f"/api/workspace/sessions/{sid}").status_code, 404)

    def test_invitation_one_use_and_teacher_cannot_invite(self):
        c, _, token = self.teacher()
        self.assertEqual(
            c.post(
                "/api/workspace/activate",
                json={
                    "token": token,
                    "name": "Other",
                    "subject": "Graphs",
                    "password": self.password,
                },
            ).status_code,
            400,
        )
        self.assertEqual(c.get("/api/workspace/admin").status_code, 403)
        self.assertEqual(c.post("/api/workspace/admin/invite", json={}).status_code, 403)
        self.assertEqual(c.post("/api/workspace/login", json=[]).status_code, 400)

    def test_private_banks_and_removed_subject_permissions(self):
        c, u, _ = self.teacher()
        other, _, _ = self.teacher()
        task = {
            "id": "one",
            "title": "Unique private graph task",
            "prompt": "Pick",
            "type": "choice",
            "options": ["A", "B"],
            "answer": 0,
            "section": "graphs",
        }
        r = c.post(
            "/api/workspace/import",
            json={
                "title": "Private set",
                "section": "graphs",
                "mode": "permanent",
                "tasks": [task],
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(
            any(
                t["title"] == task["title"] for t in c.get("/api/workspace/catalog").json()["tasks"]
            )
        )
        self.assertFalse(
            any(
                t["title"] == task["title"]
                for t in other.get("/api/workspace/catalog").json()["tasks"]
            )
        )
        self.assertEqual(
            c.post(
                "/api/workspace/import",
                json={"title": "Bad", "section": "oop", "mode": "permanent", "tasks": [task]},
            ).status_code,
            403,
        )
        self.client.post(
            "/api/workspace/admin/users/" + u["id"], json={"sections": []}
        ).raise_for_status()
        self.assertEqual(c.get("/api/workspace/catalog").json()["tasks"], [])

    def test_api_keys_ownership_expiry_and_revocation(self):
        c, u, _ = self.teacher()
        other, _, _ = self.teacher()
        sid = db.create_session(1, {"sections": ["graphs"], "questions": [], "title": "Owned"})
        db._exec("INSERT INTO session_owners VALUES(?,?,?)", (sid, u["id"], "test"))
        self.addCleanup(db._exec, "DELETE FROM sessions WHERE id=?", (sid,))
        token = c.post("/api/workspace/keys", json={"name": "Research"}).json()
        self.assertEqual(
            other.post("/api/workspace/keys/" + token["id"] + "/revoke", json={}).status_code, 404
        )
        headers = {"Authorization": "Bearer " + token["token"]}
        self.assertEqual(c.get(f"/api/v1/sessions/{sid}", headers=headers).status_code, 200)
        self.assertEqual(other.get(f"/api/workspace/sessions/{sid}").status_code, 404)
        self.client.post(
            "/api/workspace/admin/users/" + u["id"], json={"sections": []}
        ).raise_for_status()
        self.assertEqual(c.get(f"/api/v1/sessions/{sid}", headers=headers).status_code, 403)
        db._exec("UPDATE developer_keys SET expires_at=0 WHERE id=?", (token["id"],))
        self.assertEqual(c.get("/api/v1/sessions", headers=headers).status_code, 401)

    def test_recovery_consumes_link_and_revokes_old_credentials(self):
        c, u, _ = self.teacher()
        key = c.post("/api/workspace/keys", json={"name": "Old"}).json()
        recovery = self.client.post(
            "/api/workspace/admin/invite", json={"kind": "recover", "user_id": u["id"]}
        ).json()
        fresh = TestClient(main.app)
        self.addCleanup(fresh.close)
        r = fresh.post(
            "/api/workspace/activate",
            json={"token": recovery["token"], "password": "new-long-password"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(c.get("/api/workspace/me").status_code, 401)
        self.assertEqual(
            fresh.get(
                "/api/v1/sessions", headers={"Authorization": "Bearer " + key["token"]}
            ).status_code,
            401,
        )
        self.assertEqual(
            fresh.post(
                "/api/workspace/activate",
                json={"token": recovery["token"], "password": "another-password"},
            ).status_code,
            400,
        )

    def test_password_change_requires_old_password_and_rotates_credentials(self):
        c, _u, _ = self.teacher()
        key = c.post("/api/workspace/keys", json={"name": "Old key"}).json()
        body = {
            "name": "Updated teacher",
            "subject": "Graphs",
            "password": "new-profile-password",
            "current_password": "wrong-password",
        }
        self.assertEqual(c.post("/api/workspace/account", json=body).status_code, 403)
        body["current_password"] = self.password
        self.assertEqual(c.post("/api/workspace/account", json=body).status_code, 200)
        self.assertEqual(c.get("/api/workspace/me").json()["name"], "Updated teacher")
        self.assertEqual(
            c.get(
                "/api/v1/sessions", headers={"Authorization": "Bearer " + key["token"]}
            ).status_code,
            401,
        )

    def test_legacy_room_is_hidden_and_prepared_room_can_close(self):
        listed = self.client.get("/api/workspace/rooms").json()
        self.assertNotIn("", [room["id"] for room in listed])
        c, _u, _ = self.teacher()
        rid = c.post("/api/workspace/rooms", json={}).json()["id"]
        self.assertIn(rid, [r["id"] for r in c.get("/api/workspace/rooms").json()])
        g = main.rooms[rid]
        g.save_snapshot()
        self.assertTrue(g.snapshot_file.exists())
        self.assertEqual(c.post(f"/api/workspace/rooms/{rid}/close", json={}).status_code, 200)
        self.assertNotIn(rid, main.rooms)
        self.assertFalse(g.snapshot_file.exists())
        self.assertNotIn(rid, [r["id"] for r in c.get("/api/workspace/rooms").json()])

    def test_session_time_limits_are_validated_and_isolated(self):
        c, _u, _ = self.teacher(["algorithms"])
        rid = c.post("/api/workspace/rooms", json={}).json()["id"]
        url = f"/api/workspace/rooms/{rid}/settings"
        g = main.rooms[rid]
        for invalid in (
            [],
            None,
            {"choice": True},
            {"choice": 4},
            {"sort": 3601},
            {"blank": 10.5},
            {"unknown": 30},
            {"graph": "30"},
        ):
            response = c.post(
                url, json={"title": "Timing", "taskIds": ["demo_stack"], "timeLimits": invalid}
            )
            self.assertEqual(response.status_code, 400, response.text)
            self.assertNotIn("timeLimits", g.session)
        limits = {"choice": 60, "graph": 120, "order": 90, "sort": 5, "blank": 3600}
        response = c.post(
            url, json={"title": "Timing", "taskIds": ["demo_stack"], "timeLimits": limits}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(g.session["preparation"]["timeLimits"], limits)
        for kind, seconds in limits.items():
            self.assertEqual(g.time_limit_for({"type": kind, "timeLimit": 17}), seconds * 1000)
        other_id = c.post("/api/workspace/rooms", json={}).json()["id"]
        other = main.rooms[other_id]
        task = {"type": "choice", "timeLimit": 17}
        self.assertEqual(other.time_limit_for(task), 17000)
        snapshot = g.snapshot_dict()
        self.assertEqual(snapshot["session"]["timeLimits"], limits)
        g.session["status"] = "running"
        self.assertEqual(c.post(url, json={"title": "Timing", "timeLimits": {}}).status_code, 409)
        self.assertEqual(g.session["timeLimits"], limits)
        g.session["status"] = "lobby"
        self.assertEqual(
            c.post(url, json={"title": "Defaults", "taskIds": ["demo_stack"]}).status_code, 200
        )
        self.assertEqual(g.time_limit_for(task), 17000)

    def test_location_settings_fail_without_mutating_the_room(self):
        c, _u, _ = self.teacher(["algorithms"])
        rid = c.post("/api/workspace/rooms", json={}).json()["id"]
        g = main.rooms[rid]
        baseline = copy.deepcopy(g.session)
        valid = {"latitude": 55, "longitude": 37, "accuracy": 10, "radius": 200}
        invalid = [
            True,
            [],
            "location",
            {},
            {**valid, "radius": 49},
            {**valid, "radius": 5001},
            {**valid, "accuracy": 300},
            {**valid, "latitude": 95},
            {**valid, "radius": True},
        ]
        for geo in invalid:
            with self.subTest(geo=geo):
                result = c.post(
                    f"/api/workspace/rooms/{rid}/settings",
                    json={
                        "title": "Invalid must not save",
                        "stream": 8,
                        "taskIds": ["demo_stack"],
                        "geo": geo,
                    },
                )
                self.assertEqual(result.status_code, 400, result.text)
                self.assertEqual(g.session, baseline)
        self.assertEqual(
            c.post(
                f"/api/workspace/rooms/{rid}/settings",
                json={
                    "title": "Good",
                    "taskIds": ["demo_stack"],
                    "geo": valid,
                },
            ).status_code,
            200,
        )
        self.assertEqual(c.get(f"/api/attendance/{rid}").json(), {"enabled": True})

    def test_location_attendance_uncertainty_unavailable_and_manual_decision(self):
        c, _u, _ = self.teacher(["algorithms"])
        rid = c.post("/api/workspace/rooms", json={}).json()["id"]
        self.assertEqual(
            c.post(
                f"/api/workspace/rooms/{rid}/settings",
                json={
                    "title": "Geo",
                    "taskIds": ["demo_stack"],
                    "geo": {"latitude": 55, "longitude": 37, "accuracy": 20, "radius": 200},
                },
            ).status_code,
            200,
        )
        main.rooms[rid].by_nick["Student"] = {"nick": "Student", "resume": "test-secret"}
        point = {
            "nick": "Student",
            "resume": "test-secret",
            "latitude": 55,
            "longitude": 37,
            "accuracy": 10,
            "timestamp": time.time() * 1000,
        }

        def submit(**changes):
            db._exec("UPDATE attendance_checks SET at=0 WHERE room=?", (rid,))
            return c.post(f"/api/attendance/{rid}", json={**point, **changes})

        self.assertEqual(submit().json()["status"], "in_zone")
        self.assertEqual(submit(latitude=55 + 200 / 111195).json()["status"], "needs_review")
        self.assertEqual(submit(latitude=55.01).json()["status"], "outside")
        self.assertEqual(submit(unavailable=True).json()["status"], "needs_review")
        self.assertEqual(submit(timestamp=(time.time() - 180) * 1000).status_code, 400)
        self.assertEqual(
            c.post(
                f"/api/workspace/rooms/{rid}/attendance",
                json={
                    "nick": "Student",
                    "status": "confirmed",
                },
            ).status_code,
            200,
        )
        self.assertEqual(submit(unavailable=True).json()["status"], "confirmed")
        stored = db._all("SELECT * FROM attendance_checks WHERE room=?", (rid,))[0]
        self.assertNotIn("latitude", stored)
        self.assertNotIn("longitude", stored)

    def test_room_isolation_geo_accuracy_and_manual_override(self):
        c, _u, _ = self.teacher(["algorithms"])
        other, _, _ = self.teacher()
        rid = c.post("/api/workspace/rooms", json={}).json()["id"]
        rid2 = other.post("/api/workspace/rooms", json={}).json()["id"]
        self.assertNotEqual(rid, rid2)
        self.assertEqual(
            other.post(
                f"/api/workspace/rooms/{rid}/settings", json={"title": "Hijack"}
            ).status_code,
            404,
        )
        g = main.rooms[rid]
        g.by_nick["Student"] = {"resume": "private-resume", "nick": "Student"}
        r = c.post(
            f"/api/workspace/rooms/{rid}/settings",
            json={
                "title": "Class",
                "taskIds": ["demo_stack"],
                "geo": {"latitude": 55, "longitude": 37, "accuracy": 10, "radius": 200},
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        loc = {
            "nick": "Student",
            "resume": "private-resume",
            "latitude": 55,
            "longitude": 37,
            "accuracy": 15,
            "timestamp": time.time() * 1000,
        }
        self.assertEqual(
            c.post(f"/api/attendance/{rid}", json={**loc, "resume": "wrong"}).status_code, 403
        )
        self.assertEqual(c.post(f"/api/attendance/{rid}", json=loc).json()["status"], "in_zone")
        self.assertNotIn("Student", main.rooms[rid2].by_nick)
        self.assertEqual(
            c.post(
                f"/api/workspace/rooms/{rid}/attendance",
                json={"nick": "Student", "status": "rejected"},
            ).status_code,
            200,
        )
        self.assertEqual(c.post(f"/api/attendance/{rid}", json=loc).json()["status"], "rejected")
        self.assertEqual(workspace.geo_status(0, 200, 500), "needs_review")
        self.assertEqual(workspace.geo_status(300, 200, 10), "outside")
        self.assertEqual(workspace.geo_status(190, 200, 20), "needs_review")
        self.assertLess(workspace.distance((55, 37), (55, 37)), 0.01)

    def test_report_attendance_review_is_owner_only_and_keeps_results(self):
        owner, owner_user, _ = self.teacher(["oop"])
        stranger, _, _ = self.teacher(["oop"])
        reader, reader_user, _ = self.teacher(["oop"])
        room = "grading-" + secrets.token_hex(6)
        sid = db.create_session(1, {"title": "Grading", "sections": ["oop"], "questions": []})
        for table, col in (
            ("results", "session_id"),
            ("attendance", "session_id"),
            ("session_readers", "session_id"),
            ("session_owners", "session_id"),
            ("sessions", "id"),
        ):
            self.addCleanup(db._exec, f"DELETE FROM {table} WHERE {col}=?", (sid,))
        self.addCleanup(db._exec, "DELETE FROM attendance_checks WHERE room=?", (room,))
        db._exec("INSERT INTO session_owners VALUES(?,?,?)", (sid, owner_user["id"], room))
        ranking = [{"nick": "Ada", "score": 90}, {"nick": "Bo", "score": 90}]
        for row in ranking:
            db.record_attendance(sid, row["nick"], "", "127.0.0.1")
        db.finish_session(sid, ranking)
        reader_email = db._all("SELECT email FROM users WHERE id=?", (reader_user["id"],))[0][
            "email"
        ]
        self.client.post(
            f"/api/workspace/admin/sessions/{sid}/access",
            json={"email": reader_email, "sections": ["oop"]},
        ).raise_for_status()
        url = f"/api/workspace/sessions/{sid}"

        before = owner.get(url).json()
        self.assertTrue(before["canReview"])
        # No location check and no manual decision: nobody is admitted implicitly.
        self.assertEqual(before["checks"], [])
        decision = {"nick": "Bo", "status": "confirmed"}
        self.assertEqual(stranger.post(url + "/attendance", json=decision).status_code, 404)
        self.assertFalse(reader.get(url).json()["canReview"])
        self.assertEqual(reader.post(url + "/attendance", json=decision).status_code, 403)
        self.assertEqual(owner.get(url).json()["checks"], [])
        for bad in (
            {"nick": "Nobody", "status": "confirmed"},
            {"nick": "Bo", "status": "in_zone"},
            {"nick": ["Bo"], "status": "confirmed"},
        ):
            self.assertEqual(owner.post(url + "/attendance", json=bad).status_code, 400, bad)
        self.assertEqual(owner.post(url + "/attendance", json=decision).status_code, 200)
        after = owner.get(url).json()
        self.assertEqual(
            [(c["nick"], c["status"], c["reviewed_by"]) for c in after["checks"]],
            [("Bo", "confirmed", owner_user["id"])],
        )
        # The quiz ranking, including the order of equal scores, is not rewritten.
        self.assertEqual(after["results"], before["results"])
        self.assertEqual(
            [(r["nick"], r["place"]) for r in after["results"]], [("Ada", 1), ("Bo", 2)]
        )
        owner.post(
            url + "/attendance", json={"nick": "Bo", "status": "rejected"}
        ).raise_for_status()
        self.assertEqual(owner.get(url).json()["checks"][0]["status"], "rejected")
        self.assertEqual(self.client.post(url + "/attendance", json=decision).status_code, 200)

    def start_rejection(self, client, rid, **message):
        """Send `start` straight over the teacher socket, bypassing the workspace form."""
        with client.websocket_connect(f"/teacher?room={rid}") as ws:
            ws.send_json({"type": "start", "test": True, **message})
            while True:
                reply = ws.receive_json()
                if reply["type"] == "startRejected":
                    return reply

    def run_and_finish(self, client, rid, **message):
        g = main.rooms[rid]
        with client.websocket_connect(f"/teacher?room={rid}") as ws:
            ws.send_json({"type": "start", "test": True, **message})
            deadline = time.time() + 5
            while g.session["status"] != "running" and time.time() < deadline:
                time.sleep(0.01)
            status = g.session["status"]
            order = [t["id"] for t in g.order]
            sections = (g.session.get("metadata") or {}).get("sections")
            ws.send_json({"type": "finish"})
            while g.session["status"] == "running" and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(status, "running")
        return order, sections

    def private_graph_set(self, client):
        task = {
            "id": "one",
            "title": "Private graph task",
            "prompt": "Pick",
            "type": "choice",
            "options": ["A", "B"],
            "answer": 0,
        }
        r = client.post(
            "/api/workspace/import",
            json={"title": "Graph set", "section": "graphs", "mode": "permanent", "tasks": [task]},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["set_id"] + "-0"

    def test_empty_selection_never_starts_the_whole_bank_silently(self):
        c, _u, _ = self.teacher(["algorithms"])
        rid = c.post("/api/workspace/rooms", json={}).json()["id"]
        url = f"/api/workspace/rooms/{rid}/settings"
        g = main.rooms[rid]
        message = "Choose a question set or explicitly confirm using the whole permitted bank."
        for body in ({"title": "Empty"}, {"title": "Empty", "taskIds": []}):
            r = c.post(url, json=body)
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(r.json()["detail"], message)
        for invalid in ("yes", 1, None):
            self.assertEqual(
                c.post(url, json={"title": "Empty", "allBank": invalid}).status_code, 400
            )
        # A rejected request leaves the room untouched.
        self.assertNotIn("preparation", g.session)
        self.assertNotEqual(g.session.get("title"), "Empty")
        # Direct WebSocket start without the form is refused as well.
        for extra in ({}, {"taskIds": []}, {"allBank": "true"}):
            reply = self.start_rejection(c, rid, **extra)
            self.assertEqual(reply["reason"], "empty")
            self.assertEqual(reply["error"], message)
            self.assertEqual(g.session["status"], "lobby")
            self.assertEqual(g.order, [])
        # A teacher whose permitted bank is empty cannot confirm "everything".
        nothing, _, _ = self.teacher(["db"])
        empty_room = nothing.post("/api/workspace/rooms", json={}).json()["id"]
        r = nothing.post(
            f"/api/workspace/rooms/{empty_room}/settings", json={"title": "DB", "allBank": True}
        )
        self.assertEqual(r.status_code, 400, r.text)
        # The explicit confirmation is stored and starts exactly the permitted bank.
        r = c.post(url, json={"title": "Everything", "allBank": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(g.session["preparation"]["allBank"])
        self.assertTrue(g.session["preparation"]["bankSignature"])
        permitted = {t["id"] for t in c.get("/api/workspace/catalog").json()["tasks"]}
        order, _sections = self.run_and_finish(c, rid)
        self.assertEqual(set(order), permitted)
        # A selection wins over a stray whole-bank flag.
        rid2 = c.post("/api/workspace/rooms", json={}).json()["id"]
        r = c.post(
            f"/api/workspace/rooms/{rid2}/settings",
            json={"title": "One", "taskIds": ["demo_stack", "demo_stack"], "allBank": True},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(main.rooms[rid2].session["preparation"]["allBank"])
        self.assertEqual(self.run_and_finish(c, rid2)[0], ["demo_stack"])

    def test_mixed_subject_selection_and_access_lost_before_start(self):
        c, u, _ = self.teacher(["algorithms", "graphs"])
        other, _, _ = self.teacher(["algorithms"])
        private = self.private_graph_set(c)
        chosen = ["demo_stack", private]
        # Another teacher cannot prepare a room with this teacher's private question.
        foreign = other.post("/api/workspace/rooms", json={}).json()["id"]
        r = other.post(
            f"/api/workspace/rooms/{foreign}/settings", json={"title": "X", "taskIds": chosen}
        )
        self.assertEqual(r.status_code, 400, r.text)
        self.assertNotIn("preparation", main.rooms[foreign].session)
        self.assertEqual(self.start_rejection(other, foreign, taskIds=chosen)["unavailable"], 1)

        mixed = c.post("/api/workspace/rooms", json={}).json()["id"]
        r = c.post(
            f"/api/workspace/rooms/{mixed}/settings", json={"title": "Mixed", "taskIds": chosen}
        )
        self.assertEqual(r.status_code, 200, r.text)
        order, sections = self.run_and_finish(c, mixed)
        self.assertEqual(order, chosen)
        self.assertEqual(sections, ["algorithms", "graphs"])

        # Access is revoked between preparation and Start.
        explicit = c.post("/api/workspace/rooms", json={}).json()["id"]
        whole = c.post("/api/workspace/rooms", json={}).json()["id"]
        for rid, body in ((explicit, {"taskIds": chosen}), (whole, {"allBank": True})):
            r = c.post(f"/api/workspace/rooms/{rid}/settings", json={"title": "Later", **body})
            self.assertEqual(r.status_code, 200, r.text)
        self.client.post(
            "/api/workspace/admin/users/" + u["id"], json={"sections": ["algorithms"]}
        ).raise_for_status()
        reply = self.start_rejection(c, explicit)
        self.assertEqual((reply["reason"], reply["unavailable"]), ("unavailable", 1))
        g = main.rooms[explicit]
        self.assertEqual(g.session["status"], "lobby")
        self.assertEqual(g.order, [])
        # The forbidden question is neither started nor silently dropped from the selection.
        self.assertEqual(g.session["preparation"]["taskIds"], chosen)
        self.assertEqual(self.start_rejection(c, whole)["reason"], "changed")
        self.assertEqual(main.rooms[whole].session["status"], "lobby")
        # After reviewing, the teacher prepares again with what is still permitted.
        r = c.post(
            f"/api/workspace/rooms/{explicit}/settings",
            json={"title": "Later", "taskIds": chosen},
        )
        self.assertEqual(r.status_code, 400, r.text)
        r = c.post(
            f"/api/workspace/rooms/{explicit}/settings",
            json={"title": "Later", "taskIds": ["demo_stack"]},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.run_and_finish(c, explicit)[0], ["demo_stack"])

    def test_csrf_and_legacy_master_key_blocked(self):
        self.assertEqual(
            self.client.post(
                "/api/workspace/logout", headers={"Origin": "https://evil.example"}, json={}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/auth/token",
                headers={"X-Teacher-Key": main.TEACHER_KEY},
                json={"name": "Bypass"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/export/analytics.xlsx", params={"key": main.TEACHER_KEY}).status_code,
            403,
        )

    def test_feedback_hidden_and_snapshots_are_independent(self):
        async def check():
            g = main.Game(self.uid, "unit-a")
            other = main.Game(self.uid, "unit-b")
            self.assertNotEqual(g.snapshot_file, other.snapshot_file)
            g.session["reveal"] = "teacher"
            g.session["test"] = True
            g.order = [
                {
                    "id": "q",
                    "title": "Q",
                    "prompt": "P",
                    "type": "choice",
                    "options": ["A", "B"],
                    "answer": 0,
                }
            ]
            s = {"nick": "Student", "answers": {}, "score": 0, "correct": 0}
            self.assertEqual(g.session_end_payload(s, [])["review"], [])
            ws = type("FakeWS", (), {"send_text": AsyncMock(), "scope": {}})()
            await g.send(ws, {"type": "answered", "correct": True, "points": 100})
            import json

            data = json.loads(ws.send_text.call_args.args[0])
            self.assertNotIn("correct", data)
            self.assertTrue(data["feedbackHidden"])

        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
