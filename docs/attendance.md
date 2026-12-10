# Location attendance

[English](attendance.md) · [Русский](attendance.ru.md) · [Teacher guide](teacher-guide.md)

Location attendance is optional and separate from quiz scores. It checks a student's reported browser position
against a circle centered on the teacher's position. No map provider, IP geolocation or continuous GPS tracking is used.

## Teacher: enable it before the class starts

1. Open the **HTTPS** workspace and choose **Prepare session / Configure session**. Select questions as usual.
2. In **Attendance (optional)**, check **Check attendance by location**. The checkbox remains a normal accessible
   control; it is not blocked because a browser permission has not yet been granted.
3. Set a radius from **50 to 5000 meters**. A value of 200 m is a starting point for a field trial, not an assurance
   of indoor accuracy. Be physically at the classroom when setting the center.
4. Click **Check my location** and allow the browser prompt. The page shows the reported accuracy and your radius.
   If teacher accuracy exceeds the radius, increase it, retry or use a device with a better reading.
5. Click **Open lobby**. A successful reading is reused for up to 60 seconds; after that a fresh reading is requested.
   If you skip the check button, opening the lobby requests a reading. The circle is saved with the room settings.
6. Invite students and start the quiz. Reviewing/editing location settings is a lobby action; they cannot be silently
   changed through preparation after the class starts. Re-saving enabled location settings can determine a new center.

![Teacher location controls](images/attendance/setup.en.png)

The screenshot uses synthetic data and a mocked position, not a real teacher's coordinates. The form's action row is
separate from its scroll area, so it cannot cover the attendance checkbox in Safari or on small screens.

## Safari and device permissions

Permission is controlled by the browser and operating system. The application cannot grant it for you.
On Mac, check **Safari → Settings → Websites → Location** for this HTTPS site (Ask or Allow), and
**System Settings → Privacy & Security → Location Services** for the relevant browser/system services.
Apple documents [per-site Safari permissions](https://support.apple.com/en-az/guide/safari/ibrw7f78f7fe/mac)
and [device Location Services](https://support.apple.com/guide/personal-safety/manage-location-services-settings-ips9bf20ad2f/1.0/web/1.0).
After changing a denied permission, retry **Check my location**, reloading the site if Safari requires it.

- **Permission denied:** review both permission layers, or uncheck location attendance and use manual presence.
- **Position unavailable:** the device/OS could not produce a position; try another device or manual confirmation.
- **Timeout:** no reading arrived within up to 50 seconds across two attempts; retry when conditions improve.
- **Insecure/embedded page:** open the HTTPS application directly. Ordinary public HTTP/IP URLs do not provide
  browser geolocation; local development may be treated specially by the browser.
- **Imprecise teacher location:** the reported accuracy must not exceed the chosen radius. Do not interpret
  an enlarged radius as proof that a particular classroom is covered precisely.

No question selection or live class is discarded because a location request fails. An invalid radius/location is
rejected before those room settings are changed. You can turn the optional check off before opening the lobby.

## Student: one reading on demand

After joining, the student sees **Confirm attendance** if location attendance is enabled. Clicking it requests a
fresh reading with a 20-second high-accuracy attempt, followed on timeout/unavailability by a 30-second normal-accuracy attempt (cached positions up to 30 seconds old are allowed). The request uses that student's private
resume secret and nickname for the current room. Rejoining restores the same participant; a nickname alone cannot
submit another participant's presence.

Permission denial or a missing position is sent as `unavailable` and recorded as **needs_review**. The reason remains
visible to the student. Answering and reconnecting use their independent game connection and are not blocked.
A retry is allowed; the server rate-limits presence updates to roughly one per 10 seconds. Stale coordinates
(older/newer by over two minutes), invalid values and unauthenticated submissions are rejected.

## How the status is calculated

The server calculates great-circle distance `d` from the saved teacher center. Uncertainty `u` is conservatively
taken as the sum of teacher and student reported accuracies. Radius is `r`.

| Status | Meaning |
| --- | --- |
| `in_zone` | With acceptable uncertainty, `d + u < r`. |
| `outside` | With acceptable uncertainty, the uncertainty interval lies beyond the circle. |
| `needs_review` | Position unavailable, total uncertainty exceeds the radius, or the uncertainty interval reaches/crosses the circle boundary. |
| `confirmed` | The teacher manually confirmed presence. |
| `rejected` | The teacher manually marked the participant absent. |
| `not_required` | This room does not require the location check. |

A student near the boundary is reviewed rather than automatically rejected. Reported accuracy is an estimate,
not a guarantee. A VPN is not used as a presence criterion: no IP-to-location check participates in this calculation.
Devices can nevertheless provide poor or spoofed positions; the teacher can review the top-ranked students in person.

## Review, export and data

Under **Current session → Participants**, use **Confirm presence** or **Not present**. These manual decisions take
priority over later student location submissions. Finished rooms reject new automatic location checks and require
manual review; room controls are available until normal room retirement/closure. Saved reports remain available.

The normal leaderboard retains all quiz scores. In a saved report, **Analytics → Leaderboard** switches between
**All participants** and **Eligible for grading**. The eligible list is derived from the saved ranking: it shows a
separate grading rank next to the unchanged overall rank and score, and equal scores keep the order of the overall
ranking. The teacher chooses the eligibility rule explicitly:

| Rule | Admitted statuses |
| --- | --- |
| **Manual confirmation only** (default) | `confirmed` |
| **Manual confirmation or confident in-zone** | `confirmed`, `in_zone` |

No other status admits a participant. A missing check, `not_required`, `needs_review` and `outside` all stay out of
the grading list, so a session without a location check never makes everyone eligible automatically; they are
counted as awaiting review until the teacher decides. Location remains supporting evidence, not proof of identity.

The session owner (or an administrator) can use **Confirm presence** / **Not present** directly in the report; the
eligible list is recalculated immediately. Colleagues with a read-only report grant see both rankings but cannot
change decisions. **Export CSV** first lists the participants still awaiting review, then offers
**All participants · CSV** and **Eligible for grading · CSV**. The latter uses the rule selected on screen and
contains grading rank, overall rank, score, attendance status and the rule. Nothing rewrites the original ranking or
awards grades automatically.

Raw student latitude/longitude is not stored in attendance records. The record contains status, distance, accuracy,
time and, for manual decisions, reviewer identity. The teacher center is part of private room configuration and its
recovery snapshot, not a public attendance response. The public options endpoint exposes only whether the check is enabled.

## Validation and practical limits

`tools/check_geolocation.cjs` runs mocked location scenarios in Chromium and WebKit, including normal mouse hits
on the checkbox at five viewport sizes, permission/error paths, accuracy/radius validation, EN/RU and independent
student fallback. Backend tests verify uncertainty, stale readings, private identity, manual overrides and no partial
room mutation on invalid location settings. These tests do not replace an indoor field trial on actual student devices.

Diagnostic errors include `GEO_1` (permission), `GEO_2` (provider unavailable), or `GEO_3` (timeout), the optional browser permission state, and the native browser message. These are displayed locally; no coordinates are included in diagnostics. A granted browser permission does not guarantee that the device can obtain a position.
