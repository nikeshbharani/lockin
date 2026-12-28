# LockIN's database: `lockin.db`

Everything LockIN knows is in one file in its data folder (`~/.local/share/lockin/` on Linux, `%APPDATA%\LockIN\`
on Windows, or `$LOCKIN_HOME`). It answers both "what do I have to do?" (the live board: `tasks`, `routines` and
`settings`) and "what did I do, and what didn't I?" (the record: `events` and `task_days`, plus every old row of
`tasks` and `routines`).

A change to the board and the event that records it are saved in one transaction: both, or neither. Only one LockIN
process writes at a time; others wait a few milliseconds.

The database is SQLite, which is built into Python, so nothing extra needs installing. The code is in
`shared/lockin_db.py`, and every LockIN app (terminal board, `lockin` commands, the reminder timer,
the Windows app) writes to it through the shared core.

## Contents

- [How it gets written](#how-it-gets-written)
- [Tables](#tables): [`events`](#events), [`tasks`](#tasks), [`routines`](#routines), [`settings`](#settings),
  [`goals`](#goals), [`task_days`](#task_days), [`meta`](#meta)
- [Example queries](#example-queries)
- [What it doesn't know](#what-it-doesnt-know)
- [Size, backups and export](#size-backups-and-export)
- [Changing the schema](#changing-the-schema)

---

## How it gets written

1. **Every change.** Every change runs inside `Store.editing()`: it locks the database, reads the latest board,
   makes the change, then compares the new state with the one before. Each difference becomes a row in `events`, and the item's row in `tasks` or `routines` is
   updated. Comparing states, instead of hooking every button, means nothing slips past: undo, redo,
   a routine putting its task on the board, the Windows widget, a `lockin` command.
   Changes made by another LockIN process are picked up as that process's own, not counted twice.
2. **When a day ends.** The first time any LockIN process runs on a new day, it records what happened on
   the day the board showed until then, in `task_days`. This happens *before* the board is cleared for the
   new day. On Linux that's normally the reminder timer, a few seconds after midnight. On Windows it's the
   app, if it's open (it runs as the widget). If the computer was off for whole days, or the app closed,
   those days are filled in from your routines and marked `estimated = 1`, up to 92 days back (a longer gap
   is more likely a wrong clock, such as a dead CMOS battery booting in 1970, than a laptop left off).
   If the date goes back (clock corrected, or flying west across midnight), recording carries on from the
   new date. Guesses about days that are now in the future are dropped, and a day that happens twice gets one
   record: a seen outcome replaces a guess, and "done" replaces "carried" or "missed". Both cases leave an
   `app`/`clock` event saying what happened.
3. **New year.** On the first run of a new year, the file is copied to `lockin-<last year>.db`.
   See [backups](#size-backups-and-export).

If a change can't be saved (disk full, folder read-only), the app says so and the board goes back to what is saved.
Small things it can do without, such as a backup it had no room for, go to `lockin_errors.log` instead.

Times are local, to the second, with the UTC offset (`2026-12-12T07:42:10+05:30`), so time-of-day insights
read the clock you were living by, even after moving time zone. Order events by `id`, not by `at`:
timestamps with different offsets don't sort as text (after flying from India to Los Angeles, a later event
can read as an earlier time). Days are `YYYY-MM-DD`. IDs are 12 random characters.

---

## Tables

### `events`

**Why it exists:** the complete, in-order history of every change. It's the only table that knows *when* and
*how* something changed: when a task was edited and what changed, when it was ticked, untimed, rescheduled,
reminded, deleted or brought back with undo, and what made the change. Any question about behaviour starts here.
Rows are only ever added.

| Column | Example | What it's for |
|---|---|---|
| `id` | `1042` | Order of events. Two events at the same second, or at times in different time zones, still have a clear order. Sort by this. |
| `at` | `2026-12-12T07:42:10+05:30` | When it happened. Used for time-of-day insights such as "you finish most tasks before 10 am". For a `done` event imported on the first run, only the day is known, so it holds just the date. |
| `day` | `2026-12-12` | The board day it belongs to. Usually the date of `at`. For `missed` and `carried`, written just after midnight, it is the day that ended. Group by this for daily, weekly or monthly figures. |
| `entity` | `task` | What kind of thing changed: `task`, `routine`, `goal`, `settings` or `app`. |
| `entity_id` | `a1f09c3e77b2` | Which one: the task, routine or goal ID. For `settings`, the setting's name (`sort`, `routine_sort`, `date_order`, `reminders`). For `app`, which app (`tui`, `desktop`). |
| `action` | `edited` | What happened. See the list below. |
| `changes` | `{"priority": [2, 1]}` | The details, as JSON. For `edited`, each field that changed as `[old, new]`. For `created`, every starting value, so an item's full story starts from its creation. Empty for actions that need no detail. |
| `source` | `tui` | What made the change. See the list below. Separates your own actions from LockIN's (`system`) and from undo. |

**Actions**

| Entity | Action | Meaning |
|---|---|---|
| task | `created` | Added: typed in, or put on the board by a routine (then `source = system`). |
| task | `edited` | Title, date, time, priority, reminder or notes changed. `changes` says which. |
| task | `done` / `undone` | Ticked / unticked. |
| task | `done_on` | It was marked as finished on an earlier day (`changes.done_on`; `day` is that day too). That day's `task_days` row becomes `done` and the task's later rows go; `changes.replaced` keeps them, and `changes.done_at` when it had been ticked, so taking it back restores them. `{"done_on": null}`: taken back (undone, reopened or moved to another day). Comes with a `done` event, unless the task was done already. |
| task | `reminded` | The reminder pop-up was sent. |
| task | `deleted` | It was removed. Its `tasks` row stays, with `deleted_at` set. If you deleted it yourself, `changes` is empty. If LockIN removed it because of a routine change, `changes` says why: `{"reason": "routine paused"}`, `"routine changed"` (it no longer runs today) or `"routine deleted"`. |
| task | `restored` | It came back after being deleted (undo). |
| task | `missed` | A routine task left unfinished when its day ended (today's copy replaces it). |
| task | `carried` | Only in databases from before 21 December 2026: a one-off task left unfinished when its day ended. It was written every night the task stayed open, repeating its `task_days` row, so it's no longer recorded: see `task_days`. |
| routine | `created`, `edited`, `deleted`, `restored` | As for tasks. `edited` covers the repeat rule, time, priority, reminder, title and notes. |
| routine | `paused` / `resumed` | Switched off / on. |
| routine | `completed` | A one-date routine whose date has passed. |
| goal | `created`, `edited`, `deleted`, `restored` | A goal or one of its steps was added, changed, deleted or brought back. |
| goal | `completed` / `reopened` | Its last step was done / it has something to do again (a step unticked or added). |
| settings | `edited` | An app setting changed, for example the sort order. |
| settings | `reminders_on` / `reminders_off` | The reminder timer was switched on or off (in Settings, or `lockin install-timer` / `remove-timer`). |
| settings | `loaded` | A copy was loaded in place of what was here (entity ID `data`). It's the first event after the copy's own. |
| app | `opened` / `closed` | The board (`tui`) or the Windows app (`desktop`) was opened or closed. |
| app | `clock_back` | `entity_id` is `clock`. The date went back (`changes`: `from`, `to`, and `dropped_estimates`, guesses for days now in the future that were removed). |
| app | `long_gap` | `entity_id` is `clock`. More than 92 days since LockIN last ran. Only the last 92 were estimated (`changes`: `from`, `to`, `estimated_from`). |

**Sources**

| Source | Meaning |
|---|---|
| `tui` | The terminal board |
| `cli` | A `lockin` command (`add`, `done`, `ls`, ...) |
| `desktop` | The Windows app |
| `timer` | The reminder timer (`lockin notify`, every minute) |
| `system` | LockIN itself: a routine adding its task, closing a day, retiring a one-date routine |
| `undo` | Undo or redo |
| `import` | Only in databases made before 22 December 2026: taken in from `data.json`, where LockIN kept the board before `lockin.db` |

### `tasks`

**Why it exists:** the latest version of every task ever made, deleted ones included. Insights can
read a task's title, priority, routine or goal directly, without replaying its events. The board is the rows
with neither `deleted_at` nor `off_board`. A row is added when a task is created and updated
whenever it changes. It is never removed.

| Column | Example | What it's for |
|---|---|---|
| `id` | `a1f09c3e77b2` | The task's ID. Links to `events.entity_id` and `task_days.task_id`. |
| `title` | `Reply to recruiter` | Its latest title. Earlier titles are in its `edited` events. |
| `notes` | `ask about Friday` | Its notes. |
| `priority` | `1` | 1 = High, 2 = Medium, 3 = Low. For "how many High tasks do I finish?". |
| `date` | `2026-12-12` | The day it's scheduled for. Compared with `done_at`, it shows how late a task was finished. |
| `time` | `18:00` | Scheduled time, `HH:MM`, or empty for "any time". |
| `remind` | `1` | Whether a reminder was set (1/0). Paired with `reminded` events, it shows whether reminders lead to a tick. |
| `kind` | `routine` | `task` (one-off), `routine` (put on the board by a routine) or `goal` (a goal's step). The quickest way to split figures by kind. |
| `routine_id` | `r7c2...` | The routine it came from, if any. Every daily copy of a routine has the same `routine_id`, which is what makes "LeetCode: 24 of 30 days" possible. |
| `goal_id` | `g3a1...` | The goal step it belongs to, if any. Follow `goals.parent_id` up for what it's under and its goal. |
| `created_at` | `2026-12-12T08:30:00+05:30` | When it was added. Routine tasks: midnight of their day, or the moment the routine was made on its first day. |
| `created_via` | `tui` | Where it came from: `tui`, `cli`, `desktop`, `routine`, `goal`, or `import` (it existed before the log; only in databases made before 22 December 2026). |
| `done_at` | `2026-12-12T19:05:41+05:30` | When it was ticked. Cleared if unticked. For tasks ticked before the log began, only the day is known, so it holds just the date (`2026-11-21`). |
| `deleted_at` | `2026-12-13T09:00:12+05:30` | When you deleted it. Cleared if it was restored. Empty for tasks that only left the board (missed, or tidied after 30 days), since those weren't deleted. |
| `reminded` | `1` | Whether its reminder has been sent, so it's sent once. Reset when its date or time changes. |
| `off_board` | `missed` | Why it left the board without being deleted: `missed` (a routine task whose day ended), `cleanup` (30 days after it was finished) or `replaced`. Empty while it's on the board. |

### `routines`

**Why it exists:** the latest version of every routine ever made, deleted ones included. Old routine tasks
can always show the routine's name and rule, even after the routine is deleted. A routine
is one repeating task, such as "One LeetCode problem, every day at 07:00". Each routine has its own ID, and you
can have as many as you like.

| Column | Example | What it's for |
|---|---|---|
| `id` | `r7c2e81f0a44` | The routine's ID. Every task it puts on the board carries it as `routine_id`. |
| `title` | `One LeetCode problem` | Its latest title. |
| `notes` | | Its notes. |
| `repeat` | `{"repeat": "days", "days": [0, 2, 4]}` | Its full repeat rule as JSON. `repeat` is `daily`, `weekdays`, `weekends`, `days` (with `days`, 0 = Mon ... 6 = Sun) or `once` (with `date`). With this, insights know how many times it *should* have come up. |
| `time` | `07:00` | The time its tasks get. |
| `priority` | `1` | The priority its tasks get. |
| `remind` | `1` | Whether its tasks get a reminder. |
| `goal_id` | | The goal step it belongs to, for routines that are part of a goal (such as "Rust practice, Mon/Wed/Fri"). Not used: a goal's repeating steps keep their own rule in `goals`. |
| `active` | `1` | 1 = running, 0 = paused. When it was paused or resumed is in its events. |
| `created_at` | `2026-12-01T22:10:00+05:30` | When it was made. Estimated days never count it before this. |
| `deleted_at` | | When it was deleted. |
| `last_spawned` | `2026-12-12` | The last day it put a task on the board, so it adds one a day and a task you delete stays gone. |

### `settings`

**Why it exists:** the apps' settings. A setting that isn't here has its default.

| Column | Example | What it's for |
|---|---|---|
| `key` | `sort` | The setting: `sort`, `routine_sort`, `date_order`, `mouse` (`false`: the terminal app leaves the mouse to the terminal), `terminal_theme` (`light`: its colours for a light background), `kept` (stuck tasks taken off Insights' list with "Keep it", each with the day it comes back), `show_long_overdue`, and on Windows `theme`, `show_done`, `close_to_widget`, `widget_pos`. |
| `value` | `"time"` | Its value, as JSON. |

### `goals`

**Why it exists:** goals and their steps, broken down up to four levels, in a single table. They're all rows, linked
by `parent_id`. The steps with nothing under them are the ones you do, one at a time: each puts a task on Today
(`tasks.goal_id`) when its turn comes. What's done isn't kept here but read from those tasks. The rules are at the top
of `shared/lockin_goals.py`.

| Column | Example | What it's for |
|---|---|---|
| `id` | `g3a1...` | The goal or step's ID. Tasks and routines point to it with `goal_id`. |
| `title` | `Read chapter 3` | Its title. |
| `notes` | | Its notes. |
| `parent_id` | `g2...` | The goal or step it sits under. Empty for a top-level goal. Following it up gives the whole path, such as Learn Rust → Basics → Read chapter 3. |
| `position` | `3` | Its order among its siblings (step 1, 2, 3...). Goals move one step at a time, so the order matters. |
| `deadline` | `2027-01-31` | Its deadline, if any. Goals have deadlines, and so can their steps. For "on pace?" and "days left". |
| `created_at` | | When it was made. |
| `completed_at` | `2027-01-28` | The day it was finished. For "how long did this goal take?". Cleared if it's reopened. |
| `deleted_at` | | When it was deleted. |
| `priority`, `time`, `remind` | `2`, `19:00`, `1` | What its task on Today gets, as for a routine. |
| `start` | `2027-01-04` | It doesn't come before this date. On a goal or a heading, nor does anything under it. |
| `repeat` | `{"repeat": "days", "days": [0, 2, 4]}` | A repeating step's days, as in `routines` (`daily`, `weekdays`, `weekends`, `days`). Empty: done once. |
| `times` | `12` | How many times a repeating step has to be done before the next step comes. |
| `planned_end` | `2027-01-28` | On a goal: the day its steps were planned to be finished. Moves when steps are changed, not when a day slips, so the difference is how far behind it is. |
| `skipped_on` | `2026-12-12` | The day you deleted the step's task from Today. It stays off that day and is back the next. |

Example: Learn Rust (`g1`, no parent) → Basics (`g2`, parent `g1`) → Read chapter 3 (`g3`, parent `g2`, position 3).

### `task_days`

**Why it exists:** "missed" means something *didn't* happen, and that can't be counted from events alone.
When a day ends, this table records every task that was on that day's board and what became of it. "4 of 6
done" for a day, "82% this month" or "LeetCode: 24 of 30" then becomes a simple count. One row per task per
day it sat on the board.

| Column | Example | What it's for |
|---|---|---|
| `id` | `1` | Row number. |
| `day` | `2026-12-11` | The board day. Group by it for day, week, month or year. |
| `task_id` | `b2c4...` | The task. Empty for a day when the routine never put a task on the board, because LockIN wasn't running or the routine was paused. |
| `routine_id` | `r7c2...` | The routine behind it, if any. Always set when `task_id` is empty, so the row still says what was missed. Repeated from `tasks` so per-routine figures need no join. |
| `outcome` | `done` | `done`: ticked that day. `missed`: a routine task left unfinished. `carried`: a one-off task left unfinished, moved to the next day. `paused`: the routine would have come up but was paused, so it doesn't count as missed. |
| `overdue_days` | `2` | How many days past its scheduled date the task was that day. 0 = on its own day. "Plan trip" waiting three days shows as 0, 1, 2. |
| `estimated` | `0` | 0 = seen happening. 1 = worked out afterwards for a day LockIN didn't run (computer off): what the board would have held, from your routines and open tasks. Insights can count estimated misses, leave them out, or show them separately ("3 days with no record"). If a day estimated earlier is later seen happening (only when the clock went back), the seen outcome replaces the estimate, never the other way round. |

What counts towards a day's total: every task on the board at the end of it, done or not. Deleted tasks
don't count, because deleting a task is deciding not to do it, not missing it. Neither does a task moved to a
later date during the day, since it was no longer that day's task. Its `edited` event shows the push. A task carried over counts on
every day it sat there unfinished, which makes "waited 3 days" visible.

### `meta`

**Why it exists:** facts about the database itself, as key/value pairs.

| Key | Example | What it's for |
|---|---|---|
| `schema_version` | `3` | Which layout this file has. A LockIN older than the file refuses to open it. |
| `backup_day` | `2026-12-12` | The day of the last daily backup. |
| `created_at` | `2026-12-12T19:29:20+05:30` | When this file was made. |
| `recording_since` | `2026-12-12` | The first day recorded in full. Before it, only some finished tasks are known (no misses), so per-day "x of y" starts here. |
| `imported_from` | `data.json: 18 tasks, 5 routines` | Only in databases made before 22 December 2026: what was on the board when it moved from `data.json` to `lockin.db`. |
| `board_day` | `2026-12-12` | The last day the board was set up for. When a process sees a later date, it closes the days in between. Closing happens once, even with several LockIN processes running. |
| `year` | `2026` | The year of the last run. A change of year triggers the yearly backup copy. |

---

## Example queries

Open it with `sqlite3 ~/.local/share/lockin/lockin.db`, or from Python.

```sql
-- Done vs total, per day, for December
SELECT day, SUM(outcome = 'done') AS done, SUM(outcome != 'paused') AS total
FROM task_days WHERE day LIKE '2026-12-%' GROUP BY day;

-- Completion % per week (estimated days included as missed)
SELECT strftime('%Y-W%W', day) AS week,
       ROUND(100.0 * SUM(outcome = 'done') / SUM(outcome != 'paused'), 1) AS pct
FROM task_days GROUP BY week;

-- One routine's record: "24 of 30"
SELECT r.title, SUM(d.outcome = 'done') AS done, COUNT(*) AS days
FROM task_days d JOIN routines r ON r.id = d.routine_id
WHERE d.outcome != 'paused' GROUP BY r.id;

-- Hour of day when tasks get ticked
SELECT substr(done_at, 12, 2) AS hour, COUNT(*) FROM tasks
WHERE length(done_at) > 10 GROUP BY hour;

-- Tasks whose date kept being pushed back
SELECT entity_id, COUNT(*) AS pushes FROM events
WHERE action = 'edited' AND changes LIKE '%"date"%' GROUP BY entity_id ORDER BY pushes DESC;

-- Did a reminder lead to a tick? (ordered by id: safe across time zones)
SELECT r.entity_id, r.at AS reminded, MIN(d.at) AS ticked FROM events r
JOIN events d ON d.entity_id = r.entity_id AND d.action = 'done' AND d.id > r.id
WHERE r.action = 'reminded' GROUP BY r.id;
```

## What it doesn't know

These need new features to collect, not new columns:

- How long a task took (LockIN has no timer)
- Why something was missed
- What you did with a reminder pop-up (it has no buttons yet), beyond whether you then ticked the task
- Anything before `recording_since`, except some of the tasks finished before it

## Size, backups and export

- **Size:** simulated with this schema at 5, 10 and 20 tasks a day: about **1.6, 3.2 and 6.2 MB a year**.
  It is kept indefinitely; History only *shows* the last 30 days.
- **Daily backup:** before each day's first change, the file is copied to `lockin.backup.db`, replacing the last copy
  (only if the new one passes SQLite's integrity check). If `lockin.db` is damaged, empty or missing, LockIN asks before
  restoring it, and keeps the damaged file as `lockin.damaged-<date>-<time>.db`.
- **Yearly backup:** on the first run of each new year, the file is copied to `lockin-<year>.db`
  (`lockin-2026.db`) in the same folder. That file is a snapshot of the record as the year ended. The
  live file is never split, so insights that cross the new year (streaks, goals, year-on-year) need only one
  file.
- **Export:** `lockin export` prints the whole database as JSON. `lockin export --csv FOLDER` writes one CSV
  per table. `--year 2026` limits `events` and `task_days` to that year. The other tables are always whole,
  since tasks and routines outlive a year.

## Changing the schema

- **New data point:** add a column with an empty default (old rows keep working), bump `SCHEMA_VERSION`
  in `lockin_db.py`, add the column to `ADDED` there so older files get it when they're opened, and document the column here. A rare,
  one-off detail can go in `events.changes` instead, which needs no schema change.
- **New action, source or outcome:** add it to the lists in this file. The columns are plain text, so the
  database needs no change.
- **Routine groups** (for example a "Morning routine" holding several routines) would be a `group_id` column
  on `routines` plus a small table of groups, added the same way.
