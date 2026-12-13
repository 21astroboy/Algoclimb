# Personal teacher workspace

[Русский](workspace.ru.md) · [README](../README.md)

For everyday teaching, start with the [step-by-step teacher guide](teacher-guide.md). This page covers permissions, API access and operations.

## Interface language

The workspace and sign-in screen default to English and offer an EN/RU switch. The browser stores the preference in `ac.language`; a failed language-pack request falls back to English. Switching retains the current selection and form values. Localization applies to interface strings. Question text, answers, names, set titles and session titles keep their original language.

## Accounts without SMTP

1. The owner creates an invitation under **Administration → Invite teacher**, assigns subjects and sends the link privately through an existing communication channel.
2. The link is single-use and expires in 48 hours. The teacher enters their name, teaching subject/institution and a password (10–256 characters). The invitation binds the email login; email is not verified by an email provider.
3. Teachers subsequently sign in with their personal login/password. Sessions use HttpOnly, SameSite cookies (Secure under HTTPS), with a 12-hour lifetime. Passwords are salted PBKDF2-HMAC-SHA256 hashes; invitation, login and API secrets are stored as hashes.
4. For a forgotten password, the owner checks the colleague's identity out of band and generates a **one-hour recovery link**. Consuming it changes the password, revokes previous logins/API keys and invalidates the link. Reissuing recovery invalidates the previous link. Cancel unused invitations in Administration.
5. The owner can revoke credentials, edit subject access, suspend now or after current running classes, and remove access while retaining attribution. Removed teachers' personal sets transfer to the owner. The owner account cannot be removed through this screen.

No SMTP server, port 25, KYC or mail delivery service is required. Keep the owner password and server access separately. Server operators can use `python tools/provision_owner.py --email admin@example.org --name 'Owner' --subject 'Teaching' --output /private/path/credentials.json` in the application environment for initial provisioning. This command refuses to replace an existing owner. Keep its output file private and outside Git. Owner recovery requires trusted server access and a database-backed one-use recovery token; never publish credentials in a GitHub issue.

## Subjects and reusable material

Algorithms, OOP, Graphs, DB and NN are the initial section catalogue. Existing `comb1` stays wholly in Graphs. The catalogue is fixed in this release; new-subject requests collect proposals for an administrator/developer to add later. Approving an existing-subject request grants the corresponding subject ID. A proposal's approval alone does not create a new subject.

Permanent JSON imports are personal to their owner and placed in an allowed section. Each import gets namespaced question IDs, so two teachers' files cannot collide. A **publish** request uses the personal set ID shown below its name in the library; owner approval makes that set available to teachers permitted to use its subject. Imported banks support all five existing task types, with size/schema validation and no partial import on failure.

A one-session import creates a separate bank for that room, with a one-hour start window. It does not change the shared library. Session snapshots preserve question conditions and correct answers for later reporting and for an exact repeat.

**Repeat** (`GET /api/workspace/sessions/{id}/repeat`) first returns a plan: the recorded composition, the source (`library`, `upload` or `legacy`), a version for every question and two separately named options. The version is an 8-character fingerprint of the recorded question (text, answer key, checker fields); the bank has no revision numbers, so a library question is "the same version" exactly when the fingerprints match. A sort array regenerated per session is not part of the fingerprint. Each question is marked `same`, `changed`, `missing` (ID no longer in the permitted library), `one_time` or, for sessions without a snapshot, `available`; nothing is dropped from the list.

- **Exact repeat** (`POST` to the same path) creates a new room whose one-use, one-hour bank is a copy of the snapshot. Start records a new session with `source: snapshot`, `repeat_of` and `origin`; the source report is only read. The snapshot is never written to `teacher_sets`, so a one-session bank stays unpublished. It is offered only to the account that ran the session (or an administrator for ownerless legacy rows); a read-only report grant and an administrator viewing another teacher's class get `403`. It is refused with a reason and a next step (`409`) when the session has no snapshot (`no_snapshot`), the snapshot is partial or cannot be run (`incomplete`), grading would differ — the recorded checker version or the recorded correct answer no longer matches the current rules (`checker`), a subject is no longer permitted (`subject`), or a question came from another teacher's set that is no longer shared (`private`). Sessions recorded before checker versions were stored are repeated with exact questions and keys and are flagged as graded by the current rules. Bump `CHECKER_VERSION` in `backend/bank.py` whenever grading logic changes.
- **Current library version** selects the recorded IDs that are still in the caller's permitted library and goes through the ordinary preparation and Start checks. It reports how many questions changed or are missing and is not an exact repeat.

Library selection accumulates across subjects and sets, and the **Session selection** panel shows its total, subjects and set names. An empty selection is rejected by `/settings` and by the teacher socket `start` unless `allBank: true` explicitly confirms the whole permitted bank; permissions are rechecked at Start. Individual checkboxes update the selected count immediately while keeping focus and filters. Random sampling uses the same pool as the visible question table, including the current subject, set, title/prompt search, type, difficulty and source. Source distinguishes the built-in bank from saved JSON sets, including authorized shared imports. Preview draws distinct questions, accepts a whole number from 1 to 500 and rejects requests larger than the filtered pool.

Preview leaves the selection intact. Add or Replace checks each sampled ID against the current client catalog and checks that the resulting selection has at most 500 questions before applying it. The server separately validates selected IDs against the permitted catalog when saving lobby settings. Start resolves library IDs against the room owner's current catalog and checks subject access for the resulting questions, including one-session imports. With no explicit selection or one-session bank configured, the server chooses from the available bank independently of the library filters.

![Workspace analytics](images/en/workspace-analytics.png)

## Personal question editor and versions

**Question library → My personal sets** lets you create an empty personal set and maintain its questions without assembling JSON: **Add question**, **Edit**, **Archive** / **Restore**. The form has type-specific fields: options plus the correct option number (choice); vertices and edges, or a property with an example graph (graph); vertices, edges, start vertex and BFS/DFS (order); array, algorithm and step count (sort); text with `___` plus answers, alternatives and dropdown options (blank). Edges are typed as `A B` or `A B 3`, one per line.

**Check & preview** calls `POST /api/workspace/tasks/check`. The server applies the importer's validator (`import_bank.validate_task`), builds the student view with the same `bank.public_task`, shows the teacher answer, and runs the reference answer through `bank.run_check`, the function that grades students. If the answer key is not accepted (for example, the example graph does not have the property) saving is rejected with an explanatory error. A property graph must include an example. The preview is drawn only from the server response, so all five formats are interpreted identically. The key check is not added to `/import`, so existing files keep working.

Each save creates a new question version (`version`; imported questions are version 1). The question ID is stable, so a new session picks up the latest version. Every set revision is appended to `teacher_set_versions`. A held session's snapshot stores `version` and the question with its answer as of the start, so the earlier report keeps showing v1 while a new session uses v2. Archiving also creates a version: the question leaves the catalog for new sessions but remains in the set, reports and editor, and can be restored. A lobby whose selection contains an archived question is rejected at Start as unavailable; the "whole bank" confirmation is compared by `id@version`.

Edits and archiving carry the loaded question's `base_version`. If it was changed in another tab or request the server answers 409 and the workspace reloads the set, so the latest version is never silently overwritten.

The editor changes only the owner's personal draft. For everyone else (including the administrator) another teacher's draft is a 404; a shared set is read-only (403) and can be copied with **Duplicate as personal draft**. Publication is still the **publish** request approved by an administrator: while it is pending the set is locked (409); once approved it is shared and not editable. Answer keys are returned only by `GET /api/workspace/sets/{id}` to the owner; `/catalog` carries only `version` and `editable`. The set's subject and the user's access to it are rechecked on every write.

## Live rooms and analytics

Finished live rooms expire after 24 hours to release memory; saved reports and attendance remain in SQLite.

Each room has an unguessable join URL and isolated roster, timers, imports and reconnect storage. Up to five unfinished rooms per teacher are permitted; close unused rooms in My sessions. One Uvicorn worker is required. SQLite and per-room snapshots live under the persistent runtime volume. Snapshots are written approximately every two seconds and on graceful shutdown; a crash can lose the most recent unsaved progress.

The teacher workspace has Overview, Question library, My sessions, Analytics, API keys and Feedback & requests. Current session appears when a room is open. Owner-only Administration contains users, invitations, recovery, keys, publication requests and an audit log.

Preparation saves the title, group, answer-reveal policy, optional per-type timing and optional attendance settings. Existing lobby settings can be revisited. Open lobby lets students join through the room link or QR code, which can also be projected. Start begins the quiz and ends fresh admissions. Students who have already joined can reconnect with their browser's resume secret.

During the quiz the teacher can pause and resume, add 15 seconds, skip a question or finish early. Skip and early finish require confirmation. Reopening a room reconnects the teacher to its existing state. Closing a lobby or finished room removes its live state, sockets and snapshot while preserving saved reports. The server rejects attempts to close a running room until it is finished.

Room management and teacher WebSocket access require the room owner or an administrator. The WebSocket rechecks the account login on each teacher message. Catalog access is limited by current subject grants and set visibility. Report detail endpoints check ownership or an explicit read grant and current subject access for teachers. A report share grants reading only.

Reports have real navigation: Overview, Leaderboard, Students, Questions and Connections. A student's page compares their answer with the correct answer for every recorded question. A question page lists all participants' answers. Connection events identify reconnects/disconnects, not their root cause. New sessions save detailed text, timing and points; old sessions cannot reconstruct answers or question versions that were never saved. Legacy sessions remain visible to the owner.

The student browser sends `tableave` when a joined student hides the page while the question screen is visible, the session is unfinished and the socket is open. Live counts appear on participant cards. Saved counts and Connections entries come from timestamped events in ordinary sessions. Practice sessions do not create ordinary saved history, and legacy reports may lack these records. Offline exits and pages killed by the OS can go unrecorded. The events give neither absence duration nor proof of misconduct. Connections also lists each outage of a running ordinary session as one interval per participant (brief repeat drops within 10 s extend it): start, recovery time, retry count, observed close code or server drop reason (`stale`, `send_failed`, `server_restart`), the client's recovery reason, and the app version. Returned, not returned and never-answered participants are counted separately, and silence is not treated as a network failure. Heartbeat and answer-acknowledgement delays are stored only as per-participant aggregates; no IP, user agent or resume secret is kept. When no cause was observed the report says it is unknown. Older sessions have no intervals.

Saved report CSV names include the session title, group/stream when present, date, session ID and scope (`all`, `grading-manual` or `grading-manual-or-zone`). The filename normalizes the title and replaces unsafe characters such as path separators and control characters while retaining Cyrillic. Example filename `algoclimb_Графы поток 2_group-2_2026-11-28_44_all.csv`.

### Classroom climb display

The Class climb board combines a mountain route with a readable ranked list. Correct answers determine checkpoint progress; points remain a separate ranking value. Students at the same checkpoint share a numbered marker rather than overlapping name labels. Click a marker to filter that group, search by full name, focus a student, show the top ten, or switch to the leaderboard alone. Large view expands the board; Escape exits it. Search focus and scroll position are retained during live updates. Longer sessions group nearby checkpoints to keep the map readable.

![Class climb with 120 synthetic participants](images/en/workspace-climb.png)

## Optional attendance by location

Enable attendance while preparing the room, request the teacher's position and choose a 50–5000 m radius. Start with a site-tested radius, for example 200 m. A center whose reported uncertainty exceeds that radius is rejected; retry with a better reading. No maps, paid geocoding service or continuous tracking are used.

Students explicitly request a fresh location reading. The server checks distance, both devices' reported accuracy and freshness. Results are **in zone**, **outside**, or **needs review**. Unavailable/denied location permission does not stop joining, answering or reconnecting. The teacher can mark **confirmed** or **rejected** independently; later location attempts cannot overwrite that manual decision. The server stores distance, accuracy, status, reviewer and time, not the student's raw latitude/longitude. The teacher's center is retained in the private room snapshot.

Browser geolocation requires HTTPS (localhost is a development exception). A normal VPN does not necessarily change device positioning, but fallback providers and location-spoofing tools can affect it. Coordinates are client-provided and cannot establish presence conclusively. Review top-ranking participants personally when awarding grades. Quiz score is not changed by attendance; The report leaderboard and CSV exports can show everyone or only participants eligible for grading under an explicit rule: manual confirmation only (default), or manual confirmation or a confident in-zone reading. The eligible list has its own grading rank and keeps the overall rank and score.

## Read-only developer access

Create a named key under API keys. Copy it once, keep it server-side and send `Authorization: Bearer <key>`. It expires after exactly 24 hours and can be revoked earlier. Authentication is checked against the current owner account, session ownership and subject permissions on each request. A teacher cannot access another teacher's report by guessing a session ID. The owner may explicitly grant read-only access to selected reports with **Share report**; grants also work for pending invitations and never transfer room controls. Current subject permissions still apply.

```sh
curl -H "Authorization: Bearer $ALGOCLIMB_API_KEY" https://your-host/api/v1/sessions
curl -H "Authorization: Bearer $ALGOCLIMB_API_KEY" https://your-host/api/v1/sessions/42/results
```

Other subresources: `answers`, `attendance`, `events`. Pagination uses `limit` and `offset`; no write/session-control access is granted. Administrator keys have owner-wide history access. The old shared-key developer portal is disabled after initial owner setup.

## Deployment and validation

Back up SQLite with its backup API and copy runtime snapshots before migration; do not simply copy a live WAL database file. Build and test a candidate image using a separate runtime volume before replacing production. Use HTTPS reverse proxying with WebSocket support. Set PUBLIC_URL to the public HTTPS host. Keep a rollback image and backup: the schema additions are additive, but a rollback will not expose new account features.

Validation includes backend authorization tests, real-browser invitation/session/report flows and an isolated synthetic-client reconnect benchmark. See [development checks](development.md#checks) and the [testing guide](../agents/testing.md). These checks do not guarantee classroom Wi-Fi, mobile OS background behavior or location accuracy; test the attendance radius on site before using it for grading.

When using Docker behind a host-side proxy, set `BIND_IP=127.0.0.1` and set `FORWARDED_ALLOW_IPS` to the actual local proxy/Docker gateway IP plus `127.0.0.1`. This lets Uvicorn recognize the original HTTPS scheme and issue Secure cookies. Do not trust arbitrary forwarded headers on a publicly exposed application port.
