# Frontend conventions and interaction design

## Files and approach

- `workspace.html` loads `workspace.css`, `workspace.js`, shared `interactions.css` and `site-footer.js`.
- `workspace.js` is plain JavaScript with page state and string-rendered views; no build step/framework.
- `student.html` includes gameplay, answer widgets and connection management inline.
- `attendance.js` implements the student attendance prompt/check flow.
- Legacy teacher, answer-key and developer pages are still served; keep shared assets compatible.
- `site-footer.js` renders the copyright, source/license link and public contacts on all main pages.

The teacher workspace supports EN/RU, with English as the default. Bank content is escaped/preserved in its own language. Use `esc()`
for untrusted strings in generated HTML, and use text content for errors. Never interpolate an uploaded
prompt, student name or URL into executable JavaScript/HTML without the correct boundary handling.
Do not use internal implementation details in ordinary teaching flow labels.

## Action handling

`button()` allocates a callback in the `events` map and renders a `data-action`. A delegated document
click listener dispatches actions and surfaces errors. `pruneActions()` removes handlers no longer
represented in the DOM after rendering. Do not attach a new document listener during each render.
The generic handler uses an in-flight busy marker to prevent duplicate activation of the same button.
Keep SVG marker keyboard handling compatible with the action map.

Views frequently re-render after teacher state updates. Preserve search input focus/caret and scroll
containers with `data-preserve-scroll`. Do not rebuild class-wide answer detail on every socket message.
The climb-board fixture verifies handler cleanup and filter/focus behavior with large rosters.

## Navigation

- The AlgoClimb logo is a real link to `/workspace` with client-side navigation to Overview.
- Each non-home section has a visible `← Back` button.
- `navigationTrail` keeps a bounded in-app page trail; navigating back does not finish or reset a room.
- Detail back actions return student → student matrix, question → question list, report tab → overview,
  report overview → report list. Generic section navigation returns to the previously visited section.
- Opening a room can reconnect the teacher socket; it must not create a new student session or reset scores.
- Dialogs have a back/close control and Escape dismissal. Closing a dialog leaves its underlying page.
- This is in-app navigation, not a promise of browser URL/history synchronization. Do not use an unguarded
  `history.back()` that can eject a teacher from the application.

## Buttons and accessibility

Use clear normal, hover, pressed, keyboard-focus, busy and disabled states. Secondary buttons have a
contrasting pale background/border; yellow primary buttons identify the main action. Color alone is not
sufficient feedback: borders/shadows/focus outlines also change. Maintain readable contrast in dark pages.
Shared styles use `:focus-visible`, `touch-action` and reduced-motion support. Avoid hover-only controls.
Do not rely on a tooltip for a destructive command; keep the existing concrete confirmation.

Dialogs use `role="dialog"`, a name and `aria-modal`. The application behind an open dialog is inert;
keyboard focus stays inside, and dismissal restores focus when the trigger still exists. Keep hidden
attendance fields out of the focus order. Verify Tab/Shift+Tab and small-screen scrolling after edits.

## Session preparation

The form is grouped into:
1. Class details: title/group and correctness reveal policy.
2. Collapsible optional timing by question type. Empty inputs retain defaults; set bounds 5–3600 seconds.
3. Optional location attendance. Radius/options appear only when enabled.

The summary is built by `composition()` from the exact `taskIds` that are sent: question count, subjects and set
names. An empty selection is never treated as the whole bank: the teacher returns to the library or ticks the
explicit `useAllBank` confirmation (sent as `allBank: true`). `Open lobby` refreshes the catalog first; if the
composition changed, nothing is sent and the dialog reopens with the unavailable count. The library's
`selectionSummary` panel and the lobby card reuse the same helper. Opening a lobby does not immediately start the quiz.
The primary action stays visually distinct. Keep the dialog responsive with one-column fields on phones
and two columns when space allows. Invalid input should leave the form open with a readable error.
Restore existing lobby settings when revisiting preparation, without exposing teacher raw coordinates.
Client validation is convenience; server validation remains mandatory.

## Analytics and live telemetry

Live teacher payloads already include per-student `tabLeaves`; surface these without another polling API.
Saved reports derive counts from timestamped `tableave` records. Keep UI labels readable (`Tab left`),
but preserve the wire/storage identifier for compatibility. Explain that visibility events are not proof
of cheating. Avoid popup placeholders for report tabs: they render distinct useful content.

## Visual verification

Use synthetic data and Playwright. Check 390px, laptop and desktop widths. Verify modal overflow, long
names, large rosters (60–120), many questions (30+) and keyboard navigation. Never take documentation
screenshots from a real class or an administrator page containing invitation/API tokens.
`CHROME_PATH` can select installed Chrome locally; CI installs Playwright Chromium.
Version workspace asset URLs when updating the script/style pair. Test static paths after deployment.

## Localization and library selection

`frontend/i18n.js` loads `frontend/locales/ru.json` before the workspace bootstraps. `tx()` translates explicit
interface literals; the `ui` tagged-template helper translates static template segments before interpolation.
Dynamic values (question text, names, session titles, HTML-escaped user data) must not be passed through a
bulk DOM translator. `uh()` is for static HTML strings only, not arbitrary user HTML. Translation is not sanitization.
The chosen language is stored in `ac.language`; switching retains the current in-memory selection and form values.
A failed language-pack request falls back to English. New controls need message keys in the same change.

Individual question checkboxes update `selectionCount` in place so focus and the open filters remain intact.
`libraryItems()` is the shared filtered catalog for the table and random sampling. Source distinguishes the
built-in bank from saved JSON sets, including authorized shared imports; it does not infer private ownership.
Sample preview does not change selection. Add/Replace rechecks current catalog membership and the 500-question
bound before applying, with no partial mutation on error. Server-side permitted-ID validation remains mandatory.

`reportFilename()` includes the session title, stream/group, date, session ID and export scope; it removes path
separators/control characters while retaining Cyrillic. Never translate or discard the user's session title.

## Public import examples

`frontend/examples/db-basics.ru.json` is an intentionally public 20-question teaching sample with answer keys, not a private bank. The upload dialog links to that file and asynchronously renders its first question as a JSON-format preview. Keep the preview derived from the download, preserve question text across EN/RU switches, and never import merely because the preview/download is opened. Preview failure must leave manual upload working. Browser coverage is `tools/check_import_examples.cjs`; bank validation and executable SQL examples are checked in `backend/test_import_bank.py`.

## Location setup layout invariant

The session dialog uses `.setup-scroll` plus a separate `.setup-actions` row; do not restore an overlapping sticky footer. A native checkbox hit must work without Playwright auto-scroll retries. Teacher coordinates are cached only in the open form for 60 seconds; explicit Check my location and lobby saving share validation. Browser denial/unavailable/timeout are distinct errors. Student fallback must preserve the reason and never block the game socket. See `tools/check_geolocation.cjs` for Chromium/WebKit coverage and `docs/attendance.md` for precise semantics.
