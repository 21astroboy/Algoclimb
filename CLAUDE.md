# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

AlgoClimb is a self-hosted live classroom quiz: FastAPI + WebSockets + SQLite backend, static HTML/CSS/JS frontend (no bundler). UI text is English; question bank content stays in its original language (often Russian). Many code comments, config comments and the `./algoclimb` script are in Russian.

## Commands

Python 3.11+ (CI uses 3.12), Node 22+.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt ruff==0.16.8 mypy==1.18.2 httpx==0.28.1
npm ci

# Run locally (ONE worker only; does not load .env automatically)
python -m uvicorn main:app --app-dir backend --host 0.0.0.0 --port 3000 --ws wsproto
# Or via Docker Compose / the wrapper: ./algoclimb up | down | restart | deploy | logs | key | status
# (`restart` does not rebuild the image; code changes need `deploy` or `up`)

# Lint / types
ruff check . && ruff format --check .
mypy                      # configured in pyproject.toml, checks backend/
npm run lint              # html-eslint + inline-JS syntax check (tools/check_frontend.cjs) + prettier

# Backend tests — run from backend/ (modules import each other as top-level: `import main`, `import bank`)
cd backend
python -m smoke_test
python -m unittest test_timers test_answers test_teacher_updates test_connection_recovery test_import_bank test_workspace
python -m unittest test_timers.TimerTests.test_session_time_limit_drives_deadline_and_restoration   # single test
python -m e2e_test        # starts its own isolated server on a free loopback port with a temp RUNTIME_DIR
cd ..

# Reliability (from repo root)
python -m unittest tools.test_reliability
python tools/reliability_test.py --students 12 --rounds 10 --disconnects --qr --idle 1

# Frontend browser checks (need `npx playwright install chromium`)
node --test tools/test_connection.cjs
python tools/demo_server.py --language en   # terminal 1 (serves 127.0.0.1:8098, temp runtime)
SCREENSHOT_LANGUAGE=en npm run test:layout  # terminal 2; also: node tools/check_workspace.cjs, npm run screenshots
```

`.github/workflows/ci.yml` is the source of truth for the full check set (it also runs `tools/check_accounts.cjs`, `check_session_timing.cjs`, `check_climb_board.cjs` against a server started with `TASK_BANK_PATH=tools/fixtures/screenshot-bank.en.json`). Note `docs/development.md` omits `test_workspace` from the unittest list; CI includes it.

## Architecture

**Single process, in-memory rooms.** `backend/main.py` defines `class Game` — one live room (lobby → running → finished, rounds, timers, scoring, student/teacher sockets). Rooms live in the module-level `rooms` dict; `rooms[""]` is the legacy global `game` (the "service room", reached via the old teacher key), and per-teacher rooms are created by `new_room()` (max 5 active per teacher, ids recorded in SQLite `room_owners`). Because state is in memory, never run more than one Uvicorn worker. Each `Game` has an `asyncio` lock; mutate room state under it.

**Persistence/recovery.** Each room periodically writes a JSON snapshot (`save_snapshot`/`load_snapshot`) to `RUNTIME_DIR` (default `backend/data/runtime`, a Docker volume) so a live session survives restarts; rooms are rehydrated at import time. `backend/db.py` holds SQLite history (sessions, attendance, answers, results, events, developer keys); `RUNTIME_DIR` env var relocates everything (tests rely on this).

**Background loops** (started in `lifespan` in `main.py`): QR/admission-code rotation, nonce sweep, a 300 ms teacher-update flush (teacher state is marked `_teacher_dirty` and coalesced, not broadcast per event), and stale-socket cleanup.

**WebSockets:** `/` is the student socket, `/teacher` the teacher socket. Answer handling order matters: `validation.valid_answer` checks payload shape first — malformed answers, answers while paused, or at/after `round_deadline` are rejected with `answerRejected {reason, message}` and do **not** spend the attempt; a structurally valid but wrong answer does. Timers are server-side; deadline is enforced even before the timeout callback fires. Timer callbacks detach themselves from `_timer`/`_reveal` before running (see `test_timers.py`) — don't reintroduce self-cancellation. During a live session teacher updates omit per-question answer arrays; full history is only in the final state.

**Other backend modules:**
- `bank.py` — loads the task bank (`TASK_BANK_PATH` → `secrets/task-bank.json` → `backend/data/task-bank.json` → `backend/data/task-bank.example.json` demo), builds public projections (no answers), and grades all five types (`choice`, `graph`, `order`, `sort`, `blank`), including graph property checks and MST weight. Choice indices refer to the per-round shuffled options.
- `workspace.py` — `register(app, rooms, new_room, teacher_key)` adds `/workspace` and `/api/workspace/*` (accounts, invitations, catalog, personal sets, history, sessions). `accounts.py` holds users/password hashing/cookie auth; `catalog.py` the subject list; `import_bank.py` validates uploaded JSON banks.
- `developer_api.py` — read-only `/api/v1/sessions...` bearer-key API (24 h keys).
- `security.py` (QR/TOTP admission, nonces), `analytics.py` + `gsheets.py` (XLSX/Sheets export).

**Frontend** (`frontend/`): served by the catch-all static route in `main.py`. `student.html` and `teacher.html` are large single files with inline `<script>`; `workspace.html` loads `workspace.js`. Scripts are referenced with cache-busting `?v=...` query strings — bump them when changing those files. ESLint/Prettier cover only `frontend/**/*.html`; JS files are syntax-checked by `tools/check_frontend.cjs` (add new JS files there).

**Config:** env vars (see `.env.example`: `PUBLIC_URL`, `TEACHER_KEY`, `QR_ROTATION`, `DOCS=1` for `/docs`, `GSHEETS`, `TASK_BANK_PATH`, ...) override `backend/config/config.json` (example in `config.example.json`) for time limits, scoring, reconnect grace, QR rotation.

## Branches

Work goes into `main` via PR. Name branches `<prefix>/<short-kebab-case-description>` in English:
- `feat/` for new features or bank content (e.g. `feat/oop2-block`, `feat/coalesce-teacher-broadcasts`)
- `fix/` for bug fixes (e.g. `fix/student-dropouts`)

`codex/` branches in history were created by the Codex agent; don't use that prefix. CI's `push` trigger only matches `main` and `feature/**`, so on `feat/`/`fix/` branches checks run only once a PR is open.

## Constraints

- `secrets/`, `.env`, `backend/config/config.json` and runtime data are private and git/Docker-ignored. Tests, demos and screenshots must use public fixtures (`tools/fixtures/`, demo bank) and fictional participants.
- Question bank format and grading semantics are documented in `docs/task-bank.md` (+ `.ru.md`); user docs are bilingual (`README.md`/`README.ru.md`, `docs/*.ru.md`) — keep both in sync when changing behavior.
