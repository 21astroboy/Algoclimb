"""Report read grants: recipient list, per-row revocation, optional term, audit and role limits.

Runs only against RUNTIME_DIR data with fictional accounts.
"""

import json
import secrets
import time
import unittest

from fastapi.testclient import TestClient

import accounts
import db
import main
import report_access
import workspace


class ReportAccessTests(unittest.TestCase):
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
                "Access Admin",
                "OOP",
                accounts.password_hash(cls.password),
            ),
        )
        cls.client.post(
            "/api/workspace/login",
            json={"email": cls.uid + "@example.org", "password": cls.password},
        ).raise_for_status()
        cls.users = [cls.uid]

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        for uid in cls.users:
            accounts.revoke_all(uid)
            for table, col in (
                ("users", "id"),
                ("account_tokens", "user_id"),
                ("session_owners", "owner_id"),
                ("room_owners", "owner_id"),
            ):
                db._exec(f"DELETE FROM {table} WHERE {col}=?", (uid,))

    def setUp(self):
        workspace._ATTEMPTS.clear()

    def invite(self, sections):
        address = secrets.token_hex(8) + "@example.org"
        token = self.client.post(
            "/api/workspace/admin/invite", json={"email": address, "sections": sections}
        ).json()["token"]
        return address, token

    def activate(self, token, name="Teacher"):
        client = TestClient(main.app)
        self.addCleanup(client.close)
        r = client.post(
            "/api/workspace/activate",
            json={"token": token, "name": name, "subject": "OOP", "password": self.password},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.users.append(r.json()["id"])
        return client, r.json()

    def teacher(self, sections=("oop",), name="Teacher"):
        address, token = self.invite(list(sections))
        client, user = self.activate(token, name)
        return client, user, address

    def session(self, owner_id=None, sections=("oop",), title="OOP report"):
        meta = {"title": title, "sections": list(sections), "questions": []}
        sid = db.create_session(1, meta)
        for table, col in (
            ("session_readers", "session_id"),
            ("session_owners", "session_id"),
            ("sessions", "id"),
        ):
            self.addCleanup(db._exec, f"DELETE FROM {table} WHERE {col}=?", (sid,))
        if owner_id:
            db._exec(
                "INSERT INTO session_owners VALUES(?,?,?)",
                (sid, owner_id, "room-" + secrets.token_hex(4)),
            )
        return sid

    def api_headers(self, client):
        key = client.post("/api/workspace/keys", json={"name": "Report reader"}).json()["token"]
        return {"Authorization": "Bearer " + key}

    def test_owner_sees_recipients_including_pending_invitation(self):
        owner, owner_user, _ = self.teacher(name="Olga Owner")
        _, _, colleague = self.teacher(name="Colin Colleague")
        pending, token = self.invite(["oop"])
        sid = self.session(owner_user["id"])
        url = f"/api/workspace/sessions/{sid}/access"
        self.assertTrue(owner.get(f"/api/workspace/sessions/{sid}").json()["canManageAccess"])
        self.assertEqual(owner.get(url).json(), {"items": [], "history": []})

        before = int(time.time())
        owner.post(url, json={"email": colleague, "sections": ["oop"]}).raise_for_status()
        # The administrator grants the second one: the list must tell the grantors apart.
        self.client.post(url, json={"email": pending, "sections": ["oop"]}).raise_for_status()
        listed = owner.get(url)
        self.assertEqual(listed.status_code, 200, listed.text)
        rows = {r["email"]: r for r in listed.json()["items"]}
        self.assertEqual(set(rows), {colleague, pending})
        self.assertEqual(rows[colleague]["name"], "Colin Colleague")
        self.assertEqual(rows[colleague]["granted_by_name"], "Olga Owner")
        self.assertGreaterEqual(rows[colleague]["granted_at"], before)
        self.assertTrue(rows[colleague]["activated"])
        self.assertEqual(rows[colleague]["state"], "active")
        self.assertIsNone(rows[colleague]["expires_at"])
        self.assertEqual(rows[pending]["granted_by_name"], "Access Admin")
        self.assertFalse(rows[pending]["activated"])
        self.assertEqual(rows[pending]["state"], "pending")
        self.assertEqual(rows[pending]["name"], "")
        # Neither invitation tokens nor their hashes are disclosed again.
        self.assertNotIn(token, listed.text)
        self.assertNotIn(accounts.digest(token), listed.text)
        self.assertNotIn("password", listed.text)

        reader, _ = self.activate(token, "Rita Reader")
        row = next(r for r in owner.get(url).json()["items"] if r["email"] == pending)
        self.assertTrue(row["activated"])
        self.assertEqual((row["state"], row["name"]), ("active", "Rita Reader"))
        self.assertEqual(reader.get(f"/api/workspace/sessions/{sid}").status_code, 200)
        # A cancelled invitation is reported instead of a forever-pending row.
        lapsed, _ = self.invite(["oop"])
        self.client.post(url, json={"email": lapsed, "sections": ["oop"]}).raise_for_status()
        db._exec("UPDATE account_tokens SET used=1 WHERE email=?", (lapsed,))
        row = next(r for r in owner.get(url).json()["items"] if r["email"] == lapsed)
        self.assertEqual(row["state"], "invitation_unavailable")
        # The administrator overview shows the same rows without secrets.
        overview = self.client.get("/api/workspace/admin")
        mine = [g for g in overview.json()["grants"] if g["session_id"] == sid]
        self.assertEqual({g["email"] for g in mine}, {colleague, pending, lapsed})
        self.assertTrue(all(g["session_title"] == "OOP report" for g in mine))
        self.assertNotIn(accounts.digest(token), overview.text)

    def test_row_revocation_and_optional_term(self):
        owner, owner_user, _ = self.teacher()
        first, _, first_email = self.teacher()
        second, _, second_email = self.teacher()
        sid = self.session(owner_user["id"])
        url = f"/api/workspace/sessions/{sid}/access"
        now = int(time.time())
        for bad in (now - 5, now, True, "tomorrow", 1.5, now + report_access.MAX_TERM + 60):
            r = owner.post(url, json={"email": first_email, "sections": ["oop"], "expires_at": bad})
            self.assertEqual(r.status_code, 400, bad)
        self.assertEqual(owner.get(url).json()["items"], [])
        until = now + 7 * 86400
        owner.post(
            url, json={"email": first_email, "sections": ["oop"], "expires_at": until}
        ).raise_for_status()
        owner.post(url, json={"email": second_email, "sections": ["oop"]}).raise_for_status()
        rows = {r["email"]: r for r in owner.get(url).json()["items"]}
        self.assertEqual(rows[first_email]["expires_at"], until)
        self.assertIsNone(rows[second_email]["expires_at"])
        # The term of an existing row can be changed or removed without a second row.
        owner.post(
            url, json={"email": first_email, "sections": ["oop"], "expires_at": None}
        ).raise_for_status()
        rows = owner.get(url).json()["items"]
        self.assertEqual(len(rows), 2)
        self.assertIsNone(next(r for r in rows if r["email"] == first_email)["expires_at"])

        # Only the chosen row is removed.
        owner.post(url, json={"email": first_email, "action": "revoke"}).raise_for_status()
        self.assertEqual([r["email"] for r in owner.get(url).json()["items"]], [second_email])
        self.assertEqual(first.get(f"/api/workspace/sessions/{sid}").status_code, 404)
        self.assertEqual(second.get(f"/api/workspace/sessions/{sid}").status_code, 200)
        again = owner.post(url, json={"email": first_email, "action": "revoke"})
        self.assertEqual(again.status_code, 404)

    def test_expiry_and_revocation_apply_in_workspace_and_api_and_stay_in_audit(self):
        owner, owner_user, _ = self.teacher(name="Olga Owner")
        reader, reader_user, address = self.teacher(["oop", "graphs"], name="Rita Reader")
        sid = self.session(owner_user["id"])
        own_sid = self.session(reader_user["id"], ["graphs"], "Own graphs report")
        url = f"/api/workspace/sessions/{sid}/access"
        until = int(time.time()) + 3600
        owner.post(
            url, json={"email": address, "sections": ["oop"], "expires_at": until}
        ).raise_for_status()
        headers = self.api_headers(reader)

        def seen():
            workspace_ids = [r["id"] for r in reader.get("/api/workspace/sessions").json()]
            api_ids = [
                r["id"] for r in reader.get("/api/v1/sessions", headers=headers).json()["items"]
            ]
            return (
                reader.get(f"/api/workspace/sessions/{sid}").status_code,
                sid in workspace_ids,
                reader.get(f"/api/v1/sessions/{sid}", headers=headers).status_code,
                reader.get(f"/api/v1/sessions/{sid}/results", headers=headers).status_code,
                sid in api_ids,
            )

        self.assertEqual(seen(), (200, True, 200, 200, True))
        # The term passes: the same login cookie and the same API key stop opening the report.
        db._exec(
            "UPDATE session_readers SET expires_at=? WHERE session_id=? AND email=?",
            (int(time.time()) - 1, sid, address),
        )
        self.assertEqual(seen(), (404, False, 404, 404, False))
        # Only this grant is lost: the key, the own report and subject access keep working.
        self.assertEqual(reader.get(f"/api/workspace/sessions/{own_sid}").status_code, 200)
        self.assertEqual(
            reader.get(f"/api/v1/sessions/{own_sid}", headers=headers).status_code, 200
        )
        self.assertEqual(reader.get("/api/workspace/catalog").status_code, 200)
        self.assertEqual(accounts.user(reader_user["id"])["sections"], ["graphs", "oop"])
        row = owner.get(url).json()["items"][0]
        self.assertEqual((row["email"], row["state"]), (address, "expired"))

        # A fresh open-ended grant restores reading; revocation closes both surfaces again.
        owner.post(url, json={"email": address, "sections": ["oop"]}).raise_for_status()
        self.assertEqual(seen(), (200, True, 200, 200, True))
        owner.post(url, json={"email": address, "action": "revoke"}).raise_for_status()
        self.assertEqual(seen(), (404, False, 404, 404, False))

        data = owner.get(url).json()
        self.assertEqual(data["items"], [])
        self.assertEqual(
            [(h["action"], h["email"], h["expires_at"]) for h in data["history"]],
            [("revoked", address, None), ("granted", address, None), ("granted", address, until)],
        )
        self.assertTrue(all(h["actor_name"] == "Olga Owner" for h in data["history"]))
        audit = [
            a
            for a in self.client.get("/api/workspace/admin").json()["audit"]
            if a["target"].startswith(f"{sid}:{address}")
        ]
        self.assertEqual(
            sorted(a["action"] for a in audit),
            [report_access.GRANTED, report_access.GRANTED, report_access.REVOKED],
        )
        self.assertTrue(all(a["actor"] == owner_user["id"] for a in audit))
        # Another report's history never leaks into this one.
        self.assertEqual(owner.get(f"/api/workspace/sessions/{own_sid}/access").status_code, 404)

    def test_subject_access_revoked_before_term_closes_reading(self):
        owner, owner_user, _ = self.teacher()
        reader, reader_user, address = self.teacher()
        sid = self.session(owner_user["id"])
        url = f"/api/workspace/sessions/{sid}/access"
        owner.post(
            url,
            json={"email": address, "sections": ["oop"], "expires_at": int(time.time()) + 86400},
        ).raise_for_status()
        headers = self.api_headers(reader)
        self.assertEqual(reader.get(f"/api/workspace/sessions/{sid}").status_code, 200)
        self.client.post(
            "/api/workspace/admin/users/" + reader_user["id"], json={"sections": []}
        ).raise_for_status()
        self.assertEqual(reader.get(f"/api/workspace/sessions/{sid}").status_code, 403)
        self.assertNotIn(sid, [r["id"] for r in reader.get("/api/workspace/sessions").json()])
        self.assertEqual(reader.get(f"/api/v1/sessions/{sid}", headers=headers).status_code, 403)
        self.assertNotIn(
            sid, [r["id"] for r in reader.get("/api/v1/sessions", headers=headers).json()["items"]]
        )
        row = owner.get(url).json()["items"][0]
        self.assertEqual(row["state"], "subject_access_revoked")
        self.assertGreater(row["expires_at"], time.time())
        # The grant itself is untouched, so restored subject access reopens it within the term.
        self.client.post(
            "/api/workspace/admin/users/" + reader_user["id"], json={"sections": ["oop"]}
        ).raise_for_status()
        self.assertEqual(reader.get(f"/api/workspace/sessions/{sid}").status_code, 200)
        self.assertEqual(owner.get(url).json()["items"][0]["state"], "active")
        # A suspended recipient is shown as such.
        self.client.post(
            "/api/workspace/admin/users/" + reader_user["id"], json={"action": "suspend"}
        ).raise_for_status()
        self.assertEqual(owner.get(url).json()["items"][0]["state"], "suspended")

    def test_only_owner_or_administrator_manages_and_recipient_cannot_reshare(self):
        owner, owner_user, _ = self.teacher()
        reader, _, reader_email = self.teacher()
        stranger, _, stranger_email = self.teacher()
        sid = self.session(owner_user["id"])
        url = f"/api/workspace/sessions/{sid}/access"
        owner.post(url, json={"email": reader_email, "sections": ["oop"]}).raise_for_status()

        self.assertFalse(reader.get(f"/api/workspace/sessions/{sid}").json()["canManageAccess"])
        self.assertEqual(reader.get(url).status_code, 403)
        share = {"email": stranger_email, "sections": ["oop"]}
        self.assertEqual(reader.post(url, json=share).status_code, 403)
        self.assertEqual(
            reader.post(url, json={"email": reader_email, "action": "revoke"}).status_code, 403
        )
        extend = {"email": reader_email, "sections": ["oop"], "expires_at": None}
        self.assertEqual(reader.post(url, json=extend).status_code, 403)
        self.assertEqual(
            reader.post(f"/api/workspace/admin/sessions/{sid}/access", json=share).status_code, 403
        )
        # A teacher without any relation to the report cannot tell it from a missing one.
        self.assertEqual(stranger.get(url).status_code, 404)
        self.assertEqual(stranger.post(url, json=share).status_code, 404)
        self.assertEqual(stranger.get("/api/workspace/sessions/999999999/access").status_code, 404)
        self.assertEqual([r["email"] for r in owner.get(url).json()["items"]], [reader_email])
        anonymous = TestClient(main.app)
        self.addCleanup(anonymous.close)
        self.assertEqual(anonymous.get(url).status_code, 401)
        self.assertEqual(anonymous.post(url, json=share).status_code, 401)

        # Recipients need subject access granted by an administrator; owners cannot bypass it.
        _, _, graphs_only = self.teacher(["graphs"])
        r = owner.post(url, json={"email": graphs_only, "sections": ["oop"]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(
            owner.post(url, json={"email": graphs_only, "sections": []}).status_code, 400
        )
        self.assertEqual(owner.post("/api/workspace/admin/invite", json={}).status_code, 403)

        # The administrator manages any report, including one without a recorded owner.
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, json={"email": reader_email, "action": "revoke"}).raise_for_status()
        legacy = self.session(None, title="Legacy report")
        legacy_url = f"/api/workspace/sessions/{legacy}/access"
        self.client.post(legacy_url, json=share).raise_for_status()
        self.assertEqual(self.client.get(legacy_url).json()["items"][0]["email"], stranger_email)
        self.assertEqual(stranger.get(legacy_url).status_code, 403)

        # An owner who lost the subject no longer reads or manages the report.
        self.client.post(
            "/api/workspace/admin/users/" + owner_user["id"], json={"sections": []}
        ).raise_for_status()
        self.assertEqual(owner.get(url).status_code, 403)
        self.assertEqual(owner.post(url, json=share).status_code, 403)

    def test_rows_granted_before_the_term_columns_keep_working(self):
        accounts.init()  # the migration is idempotent
        columns = {r["name"] for r in db._all("PRAGMA table_info(session_readers)")}
        self.assertLessEqual({"granted_at", "expires_at"}, columns)
        owner, owner_user, _ = self.teacher()
        reader, _, address = self.teacher()
        sid = self.session(owner_user["id"])
        db._exec(
            "INSERT INTO session_readers(session_id,email,sections,granted_by) VALUES(?,?,?,?)",
            (sid, address, json.dumps(["oop"]), "removed-account"),
        )
        self.assertEqual(reader.get(f"/api/workspace/sessions/{sid}").status_code, 200)
        row = owner.get(f"/api/workspace/sessions/{sid}/access").json()["items"][0]
        self.assertEqual(
            (row["granted_at"], row["expires_at"], row["granted_by_name"], row["state"]),
            (None, None, "", "active"),
        )


if __name__ == "__main__":
    unittest.main()
