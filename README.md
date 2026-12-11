<div align="center">

# AlgoClimb

**Turn a classroom quiz into a shared climb.**

Students answer on their phones. You lead the session, follow progress live, and review the results.

[![CI](https://github.com/21astroboy/Algoclimb/actions/workflows/ci.yml/badge.svg)](https://github.com/21astroboy/Algoclimb/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](https://www.python.org/)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue)](LICENSE)

[English](README.md) · [Русский](README.ru.md)

[Get started](#quick-start) · [Run a class](#run-a-class) · [Write questions](docs/task-bank.md) · [Deploy](docs/deployment.md)

</div>

![Personal teacher workspace](docs/images/en/workspace.png)

A self-hosted app for live classroom quizzes in algorithms, graph theory, combinatorics,
or any other subject. Everyone answers the same question at the same time. Students join
by QR code, and each correct answer moves them up the mountain.

The teacher workspace supports **English / Russian** with a saved language switch; English is the default. Your questions, answer options and explanations can stay
**Russian** or use any other language. The default public demo bank includes Russian questions. The screenshots below use
an English demonstration bank; the [Russian page](README.ru.md) shows Russian tasks.

## What you can do

- **Personal teacher accounts:** one-use invitations and administrator-issued recovery links; no SMTP or shared everyday password.
- **Independent classrooms:** teachers run separate sessions concurrently in one server process.
- **Subject library:** Algorithms, OOP, Graphs (including combinatorics), DB and NN; subjects contain question sets. No Topics filter.
- **JSON import:** a separate bank for one session, or a permanent personal set. Shared publication requires administrator approval.
- **Live teaching:** QR lobby, full participant names, progress lanes, pause/resume, extra time and reconnect recovery.
- **Detailed reports:** Overview, Leaderboard, Students, Questions and Connections; compare every student's submitted answer with the saved correct answer.
- **Attendance:** optional one-shot location check around the teacher's position, with uncertainty handling and manual confirmation. Quiz scores and presence are separate.
- **Scoped developer keys:** read-only access to your sessions/results for 24 hours; administrator revocation and current subject permissions apply.

[Teacher workspace: step-by-step guide](docs/teacher-guide.md) · [Русский](docs/teacher-guide.ru.md) · [Accounts and API](docs/workspace.md)

## Quick start

### With Docker

Install Docker with Compose, then:

```bash
git clone https://github.com/21astroboy/Algoclimb.git
cd Algoclimb
cp .env.example .env
./algoclimb up
```

Open **[localhost:3000/workspace](http://localhost:3000/workspace)**. Use the initial teacher key once to create the owner account, then sign in with your email login and password. Find the bootstrap key with `./algoclimb key`. Once the owner exists, legacy teacher-key access is disabled. On an already provisioned server, use the owner credentials issued by its administrator.

The app works immediately with the public demo bank. To let phones join, set `PUBLIC_URL`
in `.env` to an address reachable from those phones, then run `./algoclimb up` again.
For example, use your computer's LAN address on the same Wi-Fi. `localhost` works only
on the device running the server.

### With Python

Use Python **3.11 or newer** (3.12 is used in CI):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn main:app --app-dir backend --host 0.0.0.0 --port 3000 --ws wsproto
```

Run **one worker**: isolated live rooms are held in that process's memory. The direct Python
command reads environment variables; it does not automatically load `.env`.

## Run a class

[Read the teacher walkthrough](docs/teacher-guide.md) for question selection, lobby, climb board, attendance and reports.

1. Sign in at `/workspace` (or `/teacher` after owner setup). The workspace defaults to English. Use **Русский** or **English** on the sign-in screen or in the sidebar. The browser remembers the language, and question content stays in its original language.
2. In **Question library**, select questions or upload a JSON bank for **One session only** or **Save to my personal library**. Use **Advanced filters** for type, difficulty and source. **Preview random sample** draws 1–500 questions from the current subject, set, search and applied filters. **Add to selection** merges the sample and **Replace selection** keeps only the sample, up to 500 selected questions.
3. Under **Configure session**, set a title, group and answer feedback policy. Optional timing overrides accept 5–3600 whole seconds per question type. Leave fields blank to keep the question or platform defaults. The dialog lists the exact number of questions with their subjects and sets. An empty selection is refused unless you explicitly confirm using the whole permitted bank, and access is rechecked on Start. You can revisit **Configure session** while the lobby is open and save changes before starting.
4. Optionally enable attendance by location. On HTTPS, the teacher supplies a center and radius; 200 m is a starting point to test on site.
5. Open the lobby. Students scan that room's QR, enter their assigned nickname and select an avatar. Project only the student join screen, not your private controls.
6. Start, pause, resume, extend or skip rounds. A valid submission consumes the attempt; an invalid format does not. Recently disconnected students have a short reconnect grace period.
7. Open **My sessions → Report**. Inspect the leaderboard, individual answers and question statistics; switch the leaderboard to participants eligible for grading and export CSV for everyone or only for them.

Select **AlgoClimb** for **Overview** or use **← Back** to return within the workspace while the class continues.

Room links and reconnect secrets are separate. A room QR admits a participant but does not prove identity or physical presence.

## Question types, with examples

| Type | What students do | Example | How it is checked |
| --- | --- | --- | --- |
| **Choice** (`choice`) | Select one shuffled option. | “Which rule does a stack follow?” → LIFO. | One reference answer, indexed from zero in the bank. |
| **Graph** (`graph`) | Draw edges or select edges in a weighted graph. | Build a triangle, construct any tree, or find an MST. | Exact edges, a graph property, or minimum spanning-tree weight. |
| **Traversal** (`order`) | Select vertices in their visit order. | BFS from A → A, B, C, D, E. | Valid BFS/DFS, with any valid neighbor order. |
| **Sorting** (`sort`) | Rearrange numbers after a specified number of steps. | One bubble pass: `[5, 2, 8, 1, 9, 3]` → `[2, 5, 1, 8, 3, 9]`. | Exact intermediate array, not necessarily a fully sorted array. |
| **Blanks** (`blank`) | Type text or select dropdown values. | “A stack follows ___; adding an item uses ___.” → LIFO, push. | Every blank must match an accepted answer. |

### Choice and blanks: quizzes in any subject

Use `choice` for definitions, asymptotic complexity, combinatorial counts or reading code.
It supports **one correct option**, not multiple selection. The server shuffles the options
per round while keeping grading consistent.

Use `blank` for a formula, a code fragment, terminology or a number. Mark each field with
`___` in the template. Mix text inputs and dropdowns in one question. Text inputs ignore
case and normalize whitespace; use `alts` for synonyms. All blanks must be correct for
credit. See [complete JSON examples](docs/task-bank.md#5-fill-in-the-blanks--blank).

### Graph construction: exact answers or multiple valid solutions

A triangle can require exactly A–B, B–C and A–C. A tree question can instead accept
**any** connected n−1-edge graph: both a path and a star may be correct.
The app also supports cycles, paths, forests, regular and Eulerian graphs, complete
and complete bipartite graphs. Weighted exercises ask students to select a minimum
spanning tree, accepting alternative trees with the same minimum weight.

Graphs are simple and undirected. Some template names describe approximate structural
checks; consult the [graph checker reference](docs/task-bank.md#2-build-or-select-a-graph--graph)
before writing a precise mathematical requirement.

### Traversal and sorting: assess the process

For `order`, supply a graph, starting vertex and BFS or DFS mode. The student selects
vertices instead of guessing from options. Several valid traversal orders can pass;
alphabetical tie-breaking is not enforced.

For `sort`, choose bubble or insertion sort and the number of passes/insertions.
One bubble pass moves the largest remaining value to the end. One insertion step
extends the sorted prefix by one value. The bank supplies the expected intermediate
array. Optional per-session randomization generates new arrays and matching answers.

[Read the full authoring guide: fields, seven JSON examples, accepted answers and common mistakes →](docs/task-bank.md)

## On students' phones

<table>
  <tr>
    <td align="center"><b>Choose an answer</b></td>
    <td align="center"><b>Build a graph</b></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/images/en/student-choice.png" width="300" alt="Mobile multiple-choice question with an English prompt and controls" /></td>
    <td align="center"><img src="docs/images/en/student-graph.png" width="300" alt="Mobile graph editor with a triangle drawn by the student" /></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center"><b>Traverse a graph</b></td>
    <td align="center"><b>Apply a sorting step</b></td>
    <td align="center"><b>Fill in the blanks</b></td>
  </tr>
  <tr>
    <td><img src="docs/images/en/student-order.png" width="250" alt="English BFS question with an interactive graph" /></td>
    <td><img src="docs/images/en/student-sort.png" width="250" alt="English bubble-sort question with movable numbers" /></td>
    <td><img src="docs/images/en/student-blank.png" width="250" alt="English stack question mixing a text field and a dropdown" /></td>
  </tr>
</table>

## After the session

See who answered, which questions were difficult, and how long each response took.
The **Accuracy by question** chart labels each bar with the percentage correct among submitted answers. An em dash means zero submissions.

Tab-leave counts appear live and in saved reports. A count records the page becoming hidden during a question while connected. Offline exits can be missed, and the count gives no duration or evidence of intent.

**Export CSV** offers **All participants · CSV** and **Eligible for grading · CSV** (the eligibility rule chosen on the Leaderboard tab: manual confirmation only, or manual confirmation or in-zone). The filename includes the session title, group/stream when available, date, session ID and export scope (`all`, `grading-manual` or `grading-manual-or-zone`). The same menu also exports saved answers, correct answers, time, points, attendance and connection events as one XLSX workbook or separate CSV files; unrecorded legacy values stay empty and formula-like text is neutralized.

![Workspace analytics with separate report tabs](docs/images/en/workspace-analytics.png)

<details>
<summary>Earlier interface and student screen examples</summary>

![Session analytics from an isolated demo](docs/images/en/teacher-analytics.png)

<img src="docs/images/en/student-review.png" width="340" alt="Student results and question review, with English task text" />

**Large-class layout: 72 fictional participants across 30 checkpoints.**

![Full-width class map and readable long names in the leaderboard](docs/images/en/teacher-large-class.png)

</details>

Screenshots use public demo questions and fictional participants. The large-class view
uses a deterministic layout fixture. [Reproduce them locally](docs/development.md#screenshots).

## Scoring, timing and reconnects

- A correct answer earns points based on task difficulty, time remaining and the current
  correct-answer streak. Wrong or missing answers earn zero and reset the streak.
- With the example configuration, base points are 100, the guaranteed fraction is 0.4,
  and streak bonuses grow by 25 up to 100. Scoring values and time limits are configurable.
- Choice and blank questions share the short time limit; graph, traversal and sort use
  the longer limit. A per-task `timeLimit` in seconds overrides either default. Pausing stops the question clock. **+15s** extends it.
- A phone reconnects automatically after a detected outage. Unconfirmed answers are queued
  and retried for the same current question; an outage does not extend the server deadline.
- Reloading can restore the student using a browser-stored reconnect secret. A shared QR
  does not grant ownership of a protected nickname. Keep the original browser/storage
  when reconnecting; compatibility for older pages is described in the reliability guide.
- Recent disconnects get a short grace window before an early “everyone answered” finish.
  A student who missed the final broadcast can reconnect to recover the score and review.

**Practice** runs without writing session history. Use it for rehearsals and checking a new
bank; turn it off when you need saved attendance and results.

The synthetic reliability check completed **100 students × 30 questions**, with all 3000
answers recorded and all 122 injected disconnects restored. This is a local test, not a
capacity guarantee for classroom Wi-Fi or every VPS. See [method and limits](docs/reliability.md).

## Bring your own questions

Put your private bank in `secrets/task-bank.json`. Add optional post-session explanations
in `secrets/explanations.json`, keyed by question ID. Restart the app after changing them.
The files are mounted into Docker and excluded from Git and the image.

Start with the [question bank guide](docs/task-bank.md) and
[demo examples](backend/data/task-bank.example.json). The bank determines the subject;
the interface does not translate your content.

## Question types

A bank is a JSON array of task objects. Every task shares a common core — `id`, `type`,
`topic`, `level` (`1`–`3`, affects scoring), `title` and `prompt` — plus these optional fields:

- `hint` — a short clue shown while the question is live.
- `block` — groups the task into a named set that the UI turns into a filter.
- `timeLimit` — per-question time in seconds, overriding the default for that type.
- `figure` — an inline `<svg>…</svg>` string rendered as a static picture under the prompt
  (useful for a diagram or a monospaced directory tree). Only strings beginning with `<svg`
  are rendered.

Five `type` values are available. `choice` and `blank` are subject-agnostic and enough for any
quiz; `order`, `sort` and `graph` are specialized for algorithms and graph theory.

| Type | What the student does | Type-specific fields |
| --- | --- | --- |
| `choice` | Picks one option | `options` (list of choices), `answer` (zero-based index of the correct one). Option order is reshuffled each round. |
| `blank` | Fills gaps in a template | `template` with each gap marked `___`; `blanks` — one entry per gap: `answer` + optional `alts` for free text, or `options` for a dropdown. |
| `order` | Reproduces a traversal order | `nodes`, `edges` (`[[a, b], …]`), `start`, `mode` (`bfs` or `dfs`). Any valid traversal from the start is accepted. |
| `sort` | Arranges an array into the target state | `array`, `algo`, `steps`, and `expected` (the accepted result array). |
| `graph` | Constructs a graph on given `nodes` | one of: `requiredEdges` (exact edge set); `weighted` + `refEdges` (a minimum spanning tree); or `graphKind` (+ `graphArg`) for "any graph with a property". |

For the property-based `graph` type, `graphKind` accepts `anyTree`, `anyForest`
(`graphArg` = number of components), `anyCycle`, `anyPath`, `anyComplete`,
`anyCompleteBipartite`, `anyStar`, `anyBinaryTree`, `anyCycleChord`, `anyEulerian`,
`anyRegular` (`graphArg` = degree) and `anyComponents` (`graphArg` = number of components).
The checker accepts any graph that satisfies the property, not one fixed answer.

The UI builds its topic, type, level and set filters from whatever is present in the bank, so
adding tasks with a new `topic` or `block` makes those appear automatically. See the
[question bank guide](docs/task-bank.md) for full field semantics and multilingual notes.

### A minimal question you can adapt

Save an array like this in `secrets/task-bank.json`:

```json
[
  {
    "id": "stack_rule",
    "type": "choice",
    "topic": "Data structures",
    "level": 1,
    "title": "Stack access rule",
    "prompt": "Which rule does a stack follow?",
    "options": ["FIFO", "LIFO", "Random access"],
    "answer": 1
  }
]
```

`answer: 1` means the second original option. Add more objects to the array for other tasks.
Use `block` to group tasks into reusable sets and `figure` for an optional SVG illustration.
Explanations are a separate object such as `{ "stack_rule": "The last item added is removed first." }`.
Try a new bank in Practice before using it for assessment.

## Hosting and routine operations

| Command / setting | Purpose |
| --- | --- |
| `./algoclimb up` | Build and start the app. |
| `./algoclimb status` | Inspect the container state. |
| `./algoclimb logs` | Follow application logs. |
| `./algoclimb key` | Show the teacher key locally. |
| `./algoclimb deploy` | Pull `origin/main`, rebuild and recreate the app; update between classes. |
| `./algoclimb restart` | Restart the existing image; does not rebuild changed code. |
| `PUBLIC_URL` | Address phones can reach, used in the QR. |
| `TEACHER_KEY` | Initial owner bootstrap key; shared-key access is disabled after owner setup. |
| `QR_ROTATION=1` | Rotate admission QR codes; use `QR_INTERVAL` for the interval. |

For public hosting, configure HTTPS and WebSocket forwarding in a reverse proxy. Back up
`backend/data/runtime/`, private bank files and configuration. History is stored in SQLite;
the runtime snapshot can restore a running session after restart, but phones still have
to reconnect and the question deadline continues to matter.

Use **one application worker**. Multiple independent replicas do not share live session state.
Updating recreates the container, so deploy between classes and reload browser pages afterward.
See the [deployment guide](docs/deployment.md) for configuration, backups and recovery.

## Access, attendance and developer API

Use `/workspace` for invitations, API keys, personal sets and history. The owner chooses each teacher's allowed sections, reviews requests and can suspend access immediately or after current classes. Removing access preserves historical attribution and transfers personal sets to the owner.

In **Feedback & requests → New request**, choose an existing subject by name to request access, or choose one of your eligible personal sets by name to request publication.

API keys are issued under **API keys**, expire after 24 hours and use `Authorization: Bearer <key>`. Endpoints: `/api/v1/sessions`, `/api/v1/sessions/{id}`, and the `results`, `answers`, `attendance`, `events` subresources. Teachers only access owned sessions in currently permitted subjects; the owner can access historical sessions. Legacy master-key issuance at `/developers` is disabled after owner setup.

Geolocation uses the browser's location permission, **HTTPS**, coordinates and reported accuracy, not IP geolocation. Ordinary VPN use need not change device GPS, but IP fallback or spoofing extensions can affect results. Imprecise/unavailable readings need manual review; attendance never blocks answering or reconnection. This is a supporting presence signal, not an anti-spoofing guarantee.

See [the full guide](docs/workspace.md) for manual invitations/recovery, administrator operations, privacy and limitations. Email addresses are login names; without SMTP the app does **not** claim email verification or send password reset mail.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Teacher workspace](docs/teacher-guide.md) · [Русский](docs/teacher-guide.ru.md) | First class, JSON, controls, climb board, attendance, reports and common questions |
| [Accounts and API](docs/workspace.md) · [Русский](docs/workspace.ru.md) | Invitations, permissions, shared reports and technical limits |
| [Question banks](docs/task-bank.md) · [Русский](docs/task-bank.ru.md) | All five types, JSON examples, graph checks, formulas and explanations |
| [Deployment](docs/deployment.md) | VPS setup, HTTPS, configuration, updates, backup and recovery |
| [Development](docs/development.md) | Architecture, checks, isolated E2E tests and screenshot capture |
| [Reliability](docs/reliability.md) | Full-session load tests, reconnect faults, score integrity and measured results |

Built with **FastAPI**, **WebSockets**, **SQLite** and static HTML/CSS/JavaScript.
No frontend build is needed to run the app.

## Contributing

Start with [development setup and checks](docs/development.md). Use public fixtures and
fictional participants in tests or screenshots. Include the relevant checks with a change;
do not commit private question banks, student data, teacher keys or `.env` files.

```text
backend/        FastAPI, grading, persistence and regression tests
frontend/       Teacher, student and answer-key pages
secrets/        Local private banks and credentials (ignored)
tools/          Local demos, screenshots and reliability checks
docs/           Guides, screenshots and benchmark reports
```

Created by Kirill · [@21astroboy](https://github.com/21astroboy) · [AGPL-3.0](LICENSE)

## For contributors and coding agents

Start with [AGENTS.md](AGENTS.md) and the [agent handbook](agents/README.md). The handbook documents architecture, persistence, permissions, classroom rules, frontend navigation/accessibility, test setup, deployment and incident recovery.
[Proposed improvements with annotated screenshots](docs/backlog/README.md) · [Repository layout audit](docs/repository-layout.md).

A [ready-to-import 20-question Russian DB example](frontend/examples/db-basics.ru.json) is available directly in **Upload JSON**, with an expandable format preview. [Teacher answer notes](docs/examples/db-basics.ru.md).

[Location attendance and Safari setup](docs/attendance.md): optional radius checking, a teacher location test, clear failure messages and manual presence review.

Location troubleshooting: automatic retry with normal accuracy and local diagnostic codes are described in [attendance](docs/attendance.md).
