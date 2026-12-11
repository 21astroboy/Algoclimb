# Teacher workspace: running a class

[Русский](teacher-guide.ru.md) · [README](../README.md) · [Accounts, permissions and API](workspace.md)

The workspace defaults to English. Select **Русский** on the sign-in screen or in the sidebar to switch to Russian, and **English** to switch back. The choice survives reloads in that browser. Switching keeps your current selection and open form values. Question text, answers, names and session titles keep their original wording.

## Your first class

1. Sign in at `/workspace` with your personal login and password.
2. Open **Question library**, select a subject, use **Clear selection**, then **Select set** for the intended question set.
3. Choose **Configure session**. Enter a title, group number and feedback policy. Set timing and location attendance if needed.
4. Select **Open lobby**. Show the room QR using **Project join screen** and wait for students to join.
5. Select **Start session**. Follow **Class climb** and use the session controls as needed.
6. Afterwards, open **My sessions → Report**, review scores and attendance, and select **Export CSV**.

![Personal teacher workspace](images/en/workspace.png)

## Signing in and managing your password

The platform owner issues a private, single-use invitation valid for **48 hours**. Open it, enter your full name and teaching subject/institution, and choose a password of **10–256 characters**. The invited email becomes your login; an owner may have a separate username without an email address.

For subsequent visits, use **Username or email** and your password. A login lasts 12 hours; sign in again when it expires.

**Account & password** changes your name, teaching subject and password. It requires your current password. Saving revokes previous logins and API keys, so create replacement keys for integrations.

For a forgotten password, contact the owner for a single-use recovery link valid for one hour. Invitations and recovery links are delivered privately through your agreed communication channel. The application does not send email automatically.

## Navigation

| Section | Purpose |
| --- | --- |
| **Overview** | Available subjects, recent reports and open rooms. |
| **Question library** | Subjects, sets, search, previews and question selection. |
| **Current session** | The connected room: lobby, participants, climb board and live controls. Appears after opening a room. |
| **My sessions** | Open rooms, saved results and reports explicitly shared with you. |
| **Analytics** | Choose a report and inspect its details. |
| **API keys** | Create/revoke 24-hour read-only integration keys. |
| **Feedback & requests** | Feedback, subject requests and shared-set publication requests. |
| **Administration** | Owner only: teachers, invitations, permissions and requests. |

Subject access does not automatically expose other teachers' classes in that subject. Teachers normally see their own reports; the owner can grant read-only access to a particular report without transferring room controls.

Select **AlgoClimb** to return to **Overview**. **← Back** returns to the previous section while the room continues running. In a report, it returns from a student or question to its list, from a report tab to its overview, and from the overview to the report list. Use **← Back / Close** or Escape to dismiss a dialog. Keyboard focus returns to the opening control when possible.

## Choosing questions

In **Question library**, choose Algorithms, OOP, Graphs, DB or NN. Only permitted subjects are visible. Subjects contain shared and personal sets; an empty subject has no questions yet.

| Action | Result |
| --- | --- |
| **Preview questions** | Show that set's questions in the table. |
| **Preview → Add to selection** | Read a question and add it to the selection. |
| **Select set** | Add all questions in that set that match the current search and applied filters. |
| Question checkboxes | Add/remove individual questions. |
| **Clear selection** | Remove all accumulated selections. |
| **Search / Clear search** | Search question titles/text or reset the search. |
| **Configure session** | Prepare the classroom using your selection. |

**Selection is cumulative.** Changing subjects or previewing a different set does not clear it. The **Session selection** panel at the top of the library always shows the accumulated total with its subjects and sets, whichever subject you are browsing. Before a new class, use **Clear selection** and verify that panel.

**An empty selection never starts the whole bank by itself.** **Prepare session** shows exactly what will be sent: the number of questions, their subjects and set names. With nothing selected, choose **Back to library**, or tick **Use all N permitted questions** to confirm the whole permitted bank explicitly; otherwise **Open lobby** is refused. The server applies the same rule to direct requests.

Permissions are rechecked when you open the lobby and again on **Start session**. If subject access or a set was withdrawn in between, the forbidden questions are not started and are not dropped silently: the selection is kept, the unavailable count is explained, and you choose **Remove unavailable questions** (or pick another set) before continuing. A confirmed whole bank that changed afterwards must be reviewed and confirmed again.

The selected count updates immediately when you check or uncheck a question. Open **Advanced filters** to narrow the table by **Question type**, **Difficulty** (levels 1–3) or **Source** (**Built-in bank** or **Saved JSON sets**). Use **Apply filters** to apply your choices or **Reset filters** to clear these three filters.

Set **Random sample size** to a whole number from 1 to 500 and select **Preview random sample**. The preview lists titles drawn from the current subject, set (if selected), search and applied filters. If too few questions match, reduce the size or change the filters. **Add to selection** merges the sample with your existing selection without duplicates. **Replace selection** keeps only the sample. Either action must leave at most 500 selected questions. Closing the preview leaves the selection as it was.

## Uploading a JSON bank

Choose **Upload JSON** from Overview or the library:

1. Enter **Set / session title** and select **Subject**.
2. Under **Keep this bank**, choose **One session only** or **Save to my personal library**.
3. Select a file of at most **2 MiB**, containing **1–500 questions** as an array or an object whose `tasks` field is that array.
4. Select **Validate & import**. If validation fails, fix the indicated question/field and retry. The app does not partially import an invalid bank.

| Mode | Behavior |
| --- | --- |
| **One session only** | Creates a room with a separate bank. Start the imported bank within one hour. It is not added to the reusable library; the conducted session retains report data. |
| **Save to my personal library** | Saves the set for future classes. It is personal by default; publishing for other teachers requires owner approval. |

Minimal OOP example:

```json
[
  {
    "id": "oop-encapsulation-01",
    "section": "oop",
    "type": "choice",
    "level": 1,
    "title": "Encapsulation",
    "prompt": "Which example demonstrates encapsulation?",
    "options": [
      "Changing a private field through an object's public method",
      "Directly changing all object fields from any part of the program"
    ],
    "answer": 0
  }
]
```

`answer` is a zero-based option index. For all five question types and richer examples, see [Question banks](task-bank.md).

## Preparing the room and admitting students

The **Prepare session** dialog contains:

| Field | Meaning |
| --- | --- |
| **Session title** | A recognizable title, such as “OOP · Group 2 · Seminar 3”. |
| **Group / cohort number** | A numeric group identifier from 1 to 99999. |
| **Show answer correctness** | **After session ends** (default), **After each answer**, or **Teacher only**, which withholds the student's final correct-answer review. |
| **Check attendance by location** | Optional presence check around the teacher's position. |
| **Attendance radius (meters)** | The radius used when location attendance is enabled. |

Check the bank summary at the top of **Prepare session**. Under **Time per question type (optional)**, enter whole seconds (5–3600) separately for multiple choice, graph building, traversal/ordering, sorting and fill blanks. A blank field keeps the question’s JSON `timeLimit` or the platform default. An override takes priority for this room and affects both the countdown and the speed bonus. Saved settings survive reconnects and server recovery.

Select **Open lobby** to save settings and admit students. To make changes before starting, return to **Question library → Configure session** while the lobby is open. The saved settings are prefilled. Select **Open lobby** again to save the changes. **Start session** begins the quiz and locks the timing settings.

![Session setup with optional timing](images/en/workspace-session-setup.png)

Use the QR/link in **Student access**. **Project join screen** opens a separate window with the join information; allow pop-ups for the site if necessary. This is the join display, not a broadcast of all private teacher controls. **Copy join link** copies the link for this particular room.

Ask students to use their assigned names/identifiers consistently. **Participants** shows full names and connection states observed by the server. The same name can appear in different rooms, but another browser cannot take over an occupied nickname without the original reconnect secret.

New participants currently need to join **before Start session**. Previously joined students can reconnect during the class using their retained browser secret. Switching browsers or clearing site data can prevent them from restoring the original identity.

## Live controls

Students in a room receive the same question simultaneously. A round normally ends when all available students have answered or its timer expires; recently disconnected students receive a short reconnect grace period.

| Control | Effect |
| --- | --- |
| **Pause / Resume** | Pause/resume the current question. Answers are not accepted while paused. |
| **+15 seconds** | Extend the current question. |
| **Skip question** | End the current question early; confirmation required. |
| **Finish session** | End the class early and save results; confirmation required. |

### Current question card

Above the climb board, the private control panel shows the question in progress: its number, type, title and full prompt (with the options in the order students see them), the time left and how many participants have answered.

- The timer follows the server deadline, so it stays correct after **+15 seconds**, a pause, a page reload or a lost connection, even if your computer clock is wrong.
- The card names the current state: **Question is open**, **Paused**, **Waiting for the next question**, **Reconnecting…** or **Session finished**.
- The correct answer stays hidden until you select **Show answer**. It is hidden again for the next question and while the board is in **Large view**, and it is never sent to student screens.

An invalid answer format can be corrected and resubmitted before the deadline. A valid-format but incorrect answer consumes the attempt. Redelivery of the same answer does not award duplicate points.

### Class climb

![Climb board with 120 fictional participants](images/en/workspace-climb.png)

Mountain progress is based on **correct-answer count**; ranking is based on points. Students at the same mountain checkpoint may therefore have different scores.

- A circle's number is the number of students there, not an individual student's rank.
- Click a circle to filter its group; **clear filter** removes the checkpoint filter.
- **Find a student by full name…** searches names; **Clear search** resets it.
- **Top 10 / Show everyone** switches between the first ten places and the full list. Name/checkpoint filters remain active until cleared.
- Click a student's name to show their large summary and highlight their mountain checkpoint.
- **Leaderboard only / Show mountain** hides/restores the map.
- **Large view** expands the board. **Exit large view** or Escape returns to the workspace.

Long names wrap, the ranking scrolls, and live updates preserve search focus and scroll position. Longer sessions group neighboring checkpoints into ranges.

If the teacher status says **Reconnecting…**, wait for restoration before sending a control command: the class continues on the server. A disconnected student should return on the same device/browser with site data intact.

## Attendance and grades

Enable location attendance **before starting**, using HTTPS and browser location permission. The teacher supplies a center and a **50–5000 m** radius. For example, try 200 m on site first. If the teacher's location is too imprecise for that radius, retry or adjust the radius.

Students choose **Confirm attendance** after joining and permit a location reading. This is independent of the quiz: denied permission, VPN use or a location error should not interrupt answering.

| Status | Interpretation |
| --- | --- |
| **in zone** | The reported position, including reported uncertainty, fits within the chosen area. |
| **outside** | The reported position, including uncertainty, lies outside it. |
| **needs review** | Location is unavailable, imprecise or too close to the boundary for a clear decision. |
| **not checked** | No confirmation has been recorded. |
| **confirmed** | The teacher manually confirmed presence. |
| **rejected** | The teacher manually marked absence. |

Use **Current session → Participants → Confirm presence / Not present** to record a manual decision. A later location attempt cannot overwrite it. Check attendance before closing the room: finished live rooms remain available for about 24 hours, then only saved reports remain.

Location is supporting evidence, not proof: readings can be imprecise or spoofed. Ordinary VPN use does not necessarily change device GPS, but the device's positioning sources can affect the result. Personally verify disputed cases and top-ranked students when awarding grades.

**Quiz points and attendance are separate.** Marking absence does not delete answers, automatically change rank or zero the score. Use attendance review and the corresponding CSV filter for grading.

## Reports and export

Open **My sessions → Report**, or choose a report under **Analytics**. A finished current room also offers **Open saved report**, which takes you to the sessions list.

| Tab | Contents |
| --- | --- |
| **Overview** | Participants, overall accuracy, question chart and leading scores; cards/bars lead to details. |
| **Leaderboard** | Rank, score, correct answers and attendance. Switch **All participants** / **Eligible for grading** and choose the eligibility rule; **View all answers** opens the student report. |
| **Students** | Student × question matrix: ✓ correct, ✕ incorrect, — no answer. Names/cells open the individual report. |
| **Questions** | Type, submissions, accuracy and **Inspect answers** for a question. |
| **Connections** | Timestamped connection and page-activity events. |

The student report compares submitted/correct answers, response time and points for each recorded question. Use **Incorrect**, **No answer** and **Correct** filters to review errors. **Question statistics** opens everyone's answers to that question.

In **Accuracy by question**, the bar label is the percentage correct among submitted answers. The question number appears below the bar. Hover over or focus a bar to see the full title and correct/submitted count, and select it to inspect answers. An em dash means zero submissions. Long charts scroll horizontally.

During a session, the round header and **Participants** show tab-leave counts. Saved **Leaderboard**, **Students** and individual student reports show counts, and **Connections** lists timestamped **Tab left** events. An event can be sent when a joined student hides the page while a question is displayed and the connection is open. Switching apps, minimizing the browser or locking a phone can trigger it. Offline exits and lobby or finished screens are excluded. The count measures recorded visibility changes and gives no duration or evidence of intent. Practice sessions have no ordinary saved history, and older reports may lack events.

For grading, open **Leaderboard** and select **Eligible for grading**. The eligibility rule next to it is either **Manual confirmation only** (default) or **Manual confirmation or confident in-zone**. The list shows a new grading rank beside the unchanged overall rank and score; equal scores keep their overall order. Participants without a check, with `needs review` or `outside` are listed below as not eligible, and the session owner can use **Confirm presence** / **Not present** there: the list is recalculated immediately. A session without a location check admits nobody until you confirm participants manually. See [Location attendance](attendance.md).

**Export CSV** first shows who is still awaiting review under the selected rule. Choose an export scope.

- **All participants · CSV**: all final results with rank, student, score and attendance status.
- **Eligible for grading · CSV**: only participants admitted by the rule selected on screen, with grading rank, overall rank, score, attendance status and the rule.

The filtered export excludes `needs review` until manually confirmed. The filename includes the session title, group/stream when available, session date, ID and export scope (`all`, `grading-manual` or `grading-manual-or-zone`). For example, `algoclimb_Graphs Stream 2_group-2_2026-11-28_44_all.csv`. Legacy sessions may lack complete question snapshots or answer text; reports only show data actually retained.

**Repeat** first shows what the session consisted of: its source (question library or one-session JSON bank), every recorded question with its recorded version, and whether that question is the same, changed or missing in your library now. It does not resume the previous game. Two options are offered separately:

- **Exact repeat of the saved snapshot** starts the questions, answer keys and generated data exactly as they were shown, even if the library has since changed or the questions were deleted. A new room and a new session are created, the original report stays unchanged, and the new results are saved separately. A one-session bank is taken from the snapshot and is not added to any library. Open the lobby and start within one hour.
- **Current library version** selects the questions that are still in your library, in their current version. The dialog says how many changed after the session and how many are missing and will be left out. This is not an exact repeat.

An exact repeat is available only to the teacher who ran the session; access to a shared report is read-only and does not let you launch its questions. If an exact repeat is not possible — a legacy session without a snapshot, an incomplete snapshot, changed grading rules, lost subject access or a set that is no longer shared with you — the dialog states the reason and what to do next. If none of the questions is in your library either, upload the bank again or choose another set.

## API keys

Under **API keys → Create API key**, enter a name, choose **Generate**, and copy the secret: it is displayed once. Keys last **24 hours**; **Revoke** invalidates one sooner.

A key only reads your owned and explicitly shared reports in currently permitted subjects. It grants neither session control nor Administration access. Keep passwords, invitation links and API keys away from students and public repositories.

For endpoints/examples, see [the workspace and API guide](workspace.md#read-only-developer-access).

## Feedback and subject access

Open **Feedback & requests → New request**:

| Type | What to enter or select |
| --- | --- |
| **Feedback / report a problem** | A short summary; describe steps and approximate time in Message. |
| **Access to existing subject** | Choose a subject by name. The list includes subjects you can request access to. |
| **Propose new subject** | The proposed discipline's name and why it is needed. |
| **Publish my set for everyone** | Choose a set such as **OOP · Week 2**. The list includes your personal sets in subjects you can currently access. |

The same section shows status and the owner's reply. Approving existing-subject access grants that subject. New subjects currently require a separate catalogue change by an administrator/developer; approving a proposal does not create one automatically.

## Common questions

| Situation | Action |
| --- | --- |
| Invitation does not work | Ask the owner to check expiry, cancellation and previous use, and issue a new link if needed. |
| A subject is missing | Request access; visibility depends on your account permissions. |
| Cannot create another room | Close unused unfinished rooms via **My sessions → Close room**. The limit is five; finish running classes first. |
| Projector window is blocked | Allow pop-ups or use **Copy join link**. Admission uses the particular room's link. |
| A new student cannot join after start | New participants currently join before start. Existing participants return with their original browser. |
| Cannot see a colleague's report in the same subject | Ask the owner to use **Share report**; subject access alone is insufficient. |
| Location is unavailable | Check HTTPS/permission or confirm presence manually. |
| API access stopped | Check key expiry/revocation, account password/suspension and subject permissions; generate a replacement if needed. |
| Updated climb board does not appear | Refresh the teacher page. |

**Close room** closes admission and removes the live room without deleting saved results. Review attendance first. Finished rooms automatically release their live state after 24 hours; reports remain.

[Repository layout audit](repository-layout.md).

## Owner-only actions

Under **Administration → Invite teacher**, the owner enters an email and subjects, creates a link and privately sends it to the colleague. No email is automatically sent. **Teachers → Manage** changes permissions, issues recovery, revokes credentials, suspends now/after class, or removes access and transfers personal sets to the owner.

For a particular report, choose **Report → Share report**, enter the teacher email and report subjects, then **Grant view access**. This also works with an invitation awaiting activation. **Revoke view access** removes the grant. Room control stays with the owner. Administration is hidden from teachers and protected by server-side role checks.

### Import format and a ready DB example

**Upload JSON** now includes **Show JSON structure** and a downloadable public Russian bank of **20 DB questions**
(16 multiple choice, 4 fill blanks). The preview is a valid one-question array from that same file; the download contains all 20.
For `choice`, `answer` is a zero-based index. Choose DB, a title and one-session/permanent mode before importing the downloaded file.
Previewing or downloading never imports automatically. See the [JSON](../frontend/examples/db-basics.ru.json) and [teacher answer notes](examples/db-basics.ru.md).

## Location attendance: setup and Safari troubleshooting

See the [complete location attendance guide](attendance.md) for the enable/check/save workflow, Safari permissions, uncertainty statuses, manual decisions, export behavior and stored data. The preparation action row no longer overlays the checkbox; **Check my location** reports accuracy and actionable failures before opening the lobby.

See [attendance diagnostics](attendance.md) for automatic retry and browser permission error codes.
