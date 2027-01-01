# LockIN

A simple daily checklist with routines. Open it and you see **today's tasks, in order**. That's it.

- **Today**: everything you need to do today. Tick it off. Sort by **Priority** (default) or **Time**.
- **Routines**: things that repeat. Set one up once and it lands on your Today board by itself:
  every day, weekdays, weekends, chosen days (e.g. Mon/Wed/Fri) or one specific date, with an optional
  time and reminder.
- **Goals**: break something big into steps. One step at a time lands on Today, and you see how far you are and
  whether you're behind.
- **Insights**: your year as a grid of green squares, one a day, and the numbers that say how it's going.
- The terminal app takes your terminal's theme (Omarchy's, or any other), keeping its own colours for what they mean.
  Desktop widget on Windows, waybar module on Linux.

| Version | Folder | Tech |
|---|---|---|
| Linux terminal | `terminal/` | Python 3 + curses (standard library only) |
| Windows desktop | `windows/` | Python 3 + Tkinter, built to a single `.exe` |

Both apps share the same core (`shared/`) and keep everything in one SQLite database, `lockin.db`:
your board, routines and settings, and a record of everything that happens (tasks added, edited, ticked, missed,
deleted; routines paused; and more), which feeds History and Insights. Its tables and every field are
described in [docs/history-db.md](docs/history-db.md). The file is the same on Linux and Windows.
An Android version is planned.

## How the board works

- Every morning (and whenever you open the app), each active routine that matches today adds **one** task
  to the board. Delete it and it stays gone for the day; it comes back on the next matching day.
- Unfinished routine tasks from yesterday disappear (today's copy replaces them).
  Unfinished **one-off** tasks carry over and are marked **overdue**.
- From 7 days late, they fold into one line under the rest, **Long overdue (3)**, so they don't bury the day. Open it to
  tick or edit them, or move one or all of them to today. They count towards the day's progress once they're ticked or
  moved. A goal's step never goes there.
- Finished tasks sink to the bottom. Priority sort: High → Medium → Low, then by time.
  Time sort: earliest first, untimed tasks after.
- Routines sort the same two ways, by time to begin with. A paused routine keeps its place in the list.
- Editing a routine also updates today's copy if you haven't finished it yet.
- A task given a later date waits in **Upcoming** and joins the board on its day.

## Goals

A goal has steps, and a step can be broken down into smaller ones, up to four levels deep. The smallest ones are what you
do, in order; the ones above them are headings.

- **One step at a time.** A goal's current step is on Today as an ordinary task, marked `◎` with the goal's name. Finish it
  on its day and the next one comes tomorrow. Each goal has its own.
- **When you slip**, the step stays on Today, overdue, and nothing after it comes. Finishing it brings the next one at once,
  overdue too, and so on until you've caught up.
- **A repeating step** ("Run 3 km, Mon/Wed/Fri, 12 times") comes back on its days until you've done it that many times. Only
  then does the next step come. A missed day doesn't count: it waits, overdue, until it's done.
- **Not before:** a step (or a heading, or the whole goal) with a date waits for it, however early you are.
- **Behind** means the current step is overdue, or you've put it off to a later day. Adding or removing steps moves the plan
  along, so that isn't a slip.
- **Deadlines** are optional, on a goal or any step. One can't be set before the last day the steps need, and a step that
  would run past it is refused until you move it.
- Deleting a goal's task from Today only takes it off for that day: it's back tomorrow. To drop a step, delete it in Goals.

## Insights

The last tab, in both apps. A year of days as squares, a column a week with Monday on top, like GitHub's:

- **The shade is the share of that day's list you got done**, not how many: 3 of 3 is as green as 10 of 10.
  Pale green is up to a third, then up to two thirds, then most, and the brightest is everything. Grey is a day with
  tasks and none done; the faintest squares had nothing due. Today stays plain until you tick something.
  In foot and WezTerm (and tmux inside them) they have GitHub's rounded corners and spacing, and the day picked has a
  coloured edge (LockIN asks the terminal, so `TERM` can say something else); other terminals show smaller squares,
  with [ ] round the day picked.
- **What counts:** a paused routine wasn't due, so it never counts against you. A one-off task left open counts as
  not done on each day it waited. Days the computer was off are worked out from your routines, as History does.
  Days before LockIN kept full records only know what was finished, so they get a middle shade.
- **Filters:** All, Routines, one-off Tasks, Goals, or one routine or goal on its own (then a square is simply done or
  missed, and days it isn't due are left blank).
- **On pace?** With Goals picked, each goal's progress and how far behind it is, the furthest behind first. With one goal,
  also the day it would be finished from now on, and how that compares with its deadline.
- **The day picked** (today to begin with) is told about under the squares: "Tue 15 Dec · 4 of 6 done · not done:
  Gym, Water plants".
- **Under that**, for the filter: your streak and longest streak (a routine's skips the days it isn't due), the share
  done in the last 30 days and how it compares with the 30 before, this week so far, your best and toughest weekday
  (after three weeks), how many tasks you finish on a usual day (under All: the median of the last 30 days, once 7 of
  them had something due), the time of day by which half your tasks are done, and the year's total.

**Needs a look**, at the bottom: **stuck tasks**, the one-off tasks that keep not getting done. A task is stuck when
it's still open 3 days after its date, or when you've moved it to a later date 3 times (a move you undo doesn't
count): "Plan the trip · waiting 12 days · moved 3 times", the longest stuck first. Deal with one there: mark it done,
put it on tomorrow, edit it (make it smaller, or give it a date), drop it, or **keep it**, when you really are still on
it: it leaves the list for a week, then comes back if it's still open. Each can be undone.

Below them, **how your routines are holding up**: each running routine's last 30 due days, the weakest first ("Read 20
pages · 38% · 11 of 29 days"). One under 50% is marked, once it has been due 7 times. One that goes well on weekdays and
badly at weekends (or the other way round) says so, with what to drop. Edit it there (fewer days, another time),
pause it or delete it. Only days on the routine's present schedule count, so once you drop its weekends, their
misses go too. Today isn't counted until it's over, and one-date and paused routines aren't listed.

Apart from that list, Insights only reads: change tasks on Today and Routines. `a` still adds a task.

---

## Linux terminal

```bash
cd terminal
./install.sh             # installs `lockin` to ~/.local/bin and turns on reminders
lockin                   # open the board
```

The installer also puts LockIN in your app launcher; on Omarchy its icon is drawn in your theme's colours, like
Omarchy's own (for the papercraft and arcade icon sets). **On Omarchy** it adds, too:

- **A key to open it:** `Super + Shift + L`, or the one already open comes forward. It checks the key is free first, and
  asks before adding it when run in a terminal (where you can type another). The line goes at the end of
  `~/.config/hypr/bindings.lua`, ending `-- added by LockIN's install.sh` (delete it to drop the key). The file is
  backed up first, as `bindings.lua.lockin-backup`, and put back if Hyprland doesn't take the key.
- **LockIN on the bar:** done out of planned for today (`󰝖 2/5`, `󰄭` when all are done). Click it for a card with
  today's tasks, ticked by clicking them, and **Open LockIN**; right-click opens LockIN. It's the plugin
  `lockin.today` in `~/.config/omarchy/plugins/` (move or remove it with `omarchy bar` and `omarchy plugin`).

Elsewhere you get the launcher entry, and a suggestion for a key to set up in your desktop's keyboard settings.
Leave parts out with `--no-launcher`, `--no-key`, `--no-bar`; choose another key with `--key "SUPER + SHIFT + T"`.

The Today tab shows open tasks at the top; finished ones move to the **Done** section in the bottom
third, ticked and struck through.

**Keys** (press `?` in the app for this list; the main ones are at the bottom of the screen)

| Key | Today | Routines |
|---|---|---|
| `a` | add task | add routine |
| `Space` | done / not done | pause / resume |
| `Backspace` | done on an earlier day | |
| `Enter` or `e` | edit | edit |
| `d` | delete | delete (asks first) |
| `u` / `r` | undo / redo | undo / redo |
| `h` | history: last 30 days | the same (`Esc` comes back here) |
| `l` | upcoming: tasks for later days | the same (`Esc` comes back here) |
| `s` | switch sort: priority ↔ time | the same (sorted on its own) |
| `p` | cycle priority | |
| `m` | move an overdue task to today (on the **Long overdue** line: all of them; `Space` opens the line) | |
| `Tab` / `Shift+Tab`, `1` to `4` | switch tab (Today → Routines → Goals → Insights, and round) | switch tab |
| `↑↓` / `jk` | move (wraps around at the ends) | the same |
| mouse wheel, trackpad | scroll (stops at the ends) | the same |
| `PgUp` / `PgDn` | move a screenful (stops at the ends) | the same |
| `?` / `F1` | the shortcuts list (again closes it) | the same |
| `q` | quit | quit |

**Goals** (`3`, or `Tab`) lists your goals with how far each is and its next step, finished ones last. `a` adds one, `Enter`
opens it, and `e` and `d` edit and delete it. Inside a goal:

| Key | Does |
|---|---|
| `Space` | the step on Today is done (on a finished step: not done after all) |
| `a` | add a step after this one |
| `b` | break this step down: add a smaller one under it |
| `e` / `Enter`, `d` | edit; delete (one with steps under it asks first) |
| `Shift+↑↓`, or `K` / `J` | move it up or down |
| `←` / `→` | fold or unfold what's under a heading (`←` on a step goes up to its heading) |
| `u` / `r`, `Esc` | undo / redo, back to the list |

`lockin goals` prints them in the shell.

**Insights** (`4` or `i`, or `Tab`) opens on the list at the bottom if a task is stuck or a routine is weak, or else on
today. Two areas take the arrow keys, one at a time:
- **The days:** `↑↓` move a day, up and down the week's column as it looks, and `←→` a week. `PgUp`/`PgDn` move four
  weeks, `Home`/`End` go to the first day and today.
- **The list:** `↑↓` move through the stuck tasks, then the routines. On a task, `Space` marks it done, `t` puts it on
  tomorrow, `e` edits it, `d` drops it, `w` keeps it (off the list for a week). On a routine, `Space` pauses it, `e`
  edits it and `d` deletes it (it asks first). `Esc` goes back to the days.
- `↑↓` go round one loop: down the week's column, off its bottom into the list, off the list's bottom back to the
  top of the week (and the other way with `↑`). With nothing listed, they go round the week's column. `f` and `F` go through the filters: All, Routines, Tasks, Goals, then each routine and each goal.
A narrow terminal shows the latest weeks that fit (`‹` says there are more), following the day you move to. Without
256 colours the shades are drawn as `░ ▒ ▓ █`.

**History** (`h` on the Today tab) shows the last 30 days in place of the Today list, newest first: what you
finished each day (`[✓]`), what you missed (`[✗]`, a routine's task left undone) and what moved on unfinished
(`[→]`), with "4 of 6 done" per day, your completion rate and your streak. Days LockIN wasn't running (laptop
off) are filled in from your routines and marked *estimated*. It only knows
misses from the day LockIN started recording; before that it shows how many were done. `Space` on a finished task reopens it
(it asks first): it goes back on Today, unticked. `Space` on a missed or carried one asks if you did it that day
after all, and marks it done on that day (a routine's task for today stays to be done). `h` or `Esc` goes back to Today. `lockin history` prints the same in the shell.

**Done back then** (`Backspace` on a task): for the task you finished late last night, or days ago, and forgot to
tick. It opens on yesterday, so that's `Backspace`, `Enter`. `←→` change the day, `↑↓` the week, `Home`/`End` go to
the day you added it and today, or type a date: `-5` (days ago), `mon` (last Monday), `17` (the last 17th), `17/12`.
It shows what that does to the day's count and your streak before you save. History then has the task done on that
day, and no longer carried after it.

**Upcoming** (`l` on the Today tab) is the other way: tasks you've given a later date, grouped by day, soonest
first ("Tomorrow · Tue 15 Dec", "Fri 18 Dec  in 4 days", "Tue 1 Jun 2027  in 6 months"). The year shows
whenever it isn't this year's, so a date read differently than you meant stands out. `e`/`Enter` edits
(give it today's date to bring it onto Today now), `d` deletes, `p` cycles priority, `a` adds, `u`/`r`
undo and redo; a task can't be ticked before its day. `l` or `Esc` goes back. `lockin upcoming` prints the
same in the shell.

**Settings** (`,`, or click the gear at the top right, which is the word `Settings` without a Nerd Font): `↑↓` move, `←→` or `Space` change, `,` or `Esc` goes back.
- **Colours:** **Terminal** (the default) takes your terminal's theme around the tasks: its background, text, highlight
  colour and selected row. With Omarchy, LockIN changes along when you switch theme (Super + Ctrl + T), even while it's
  open; any other way of theming the terminal works too. What carries meaning keeps LockIN's own colours: the Insights
  greens, the ticks, the priority colours and the name. **LockIN** uses LockIN's own colours throughout.
- **Theme:** **Auto** (the default) asks the terminal whether its background is light or dark, so LockIN's own colours
  suit it; or set **Dark** or **Light** yourself.
- **Typed dates:** day, month or year first, or your region's way.
- **Reminders** and the **mouse**, on or off.
- **Save a copy** and **Load a copy**: see [Your data](#your-data).

The top bar shows your **streak**: days in a row with at least one task finished. It goes up with the day's first
tick, and a day you haven't finished anything on yet doesn't break it until it's over. Very narrow terminals leave it out.

**Mouse:** click a row to pick it and its box to tick it (a routine's dot pauses it); double-click to open or edit. Tabs,
`Sort`, the **Long overdue** line, Insights' filters and squares, and the hints at the bottom can all be clicked, and so
can everything in a form. The wheel or trackpad scrolls and stops at the ends. A click outside a form or
the shortcuts list closes it; if you've changed something in the form, it asks whether to save that first (or says what's
wrong with it, and **Keep editing** takes you to that field). `←→` and `Enter` work there too.

To select text, hold `Shift` while you drag (`Option` in iTerm2). Turning the mouse off in Settings (or `lockin mouse off`) leaves the mouse to the terminal
instead: dragging selects as usual, and LockIN takes scrolling from the `↑↓` presses the terminal sends for it. In
tmux, clicks need `set -g mouse on` in `tmux.conf`.

Holding `↑` or `↓` down stops at the ends of a list too, and the next press goes round.

Undo goes back over your last 5 changes (adds, edits, deletes, ticks, pauses), until you quit or the day ends.

In a form: `↑↓`/`Tab` move between fields, `←→` change a choice, `Space` toggles, `Enter` saves, `Esc` cancels.
While typing, `Shift` with `←→`, `Home` or `End` selects text to delete or type over, `Ctrl+W` deletes the last word and `Ctrl+U` clears the field.
Times can be typed as `7`, `7:30`, `0730`, `19:00` or `7pm`. Dates as `today`, `tomorrow`, `fri`,
`+3`, `25/12` or `2026-12-25`. A date has to be today or later (and within 5 years): a day that has
passed is refused, since there's nothing left to plan on it. A day/month without a year means the nearest
one, before or after today: on 13 Dec, `1/1` is next January, but `11/11` is last month's and is refused.
Editing an overdue task keeps its date unless you change it.

**Day or month first?** Typed dates follow your computer's region: day first (`5/12` is 5 Dec, as in India
or the UK) or month first (`12/5` is 5 Dec, as in the US). Year-first regions (Japan, China, Korea) type
`2026/12/5`, or `12/5` without the year. With no region set, it's day first. `2026-12-05` and words like
`tomorrow` work everywhere, and dates are always shown with the month's name ("Tue 15 Dec"), so they can't be
misread. Many Linux installs default to US English (`en_US`): if that's not how you write dates, change it in Settings or run
`lockin date-order dmy` (or `mdy`, `ymd`; `auto` follows the region again). `lockin date-order` shows the
current one.

**Commands** (handy in scripts or your shell startup)

```bash
lockin ls                                             # print today's board
lockin add "Reply to recruiter" -p high -t 18:00 -r   # -r = reminder
lockin add "Plan trip" -d fri
lockin done 2                                         # tick task 2 from `lockin ls`
lockin routine "One LeetCode problem" --daily -t 7:00 -p high
lockin routine "Long run" --weekends -t 8am
lockin routine "Gym" --days mon,wed,fri -t 6:30
lockin routine "Dentist" --on 2026-12-18 -t 14:00
lockin routines
lockin goals                                          # how far each goal is, and its next step
lockin export > history.json                          # everything in the database as JSON (--csv FOLDER for CSV files)
lockin history                                        # what you finished in the last 30 days
lockin upcoming                                       # tasks scheduled for later days
lockin save ~/lockin-copy.db                          # a copy of everything in one file
lockin load ~/lockin-copy.db                          # replace everything with a saved copy (asks first; -y doesn't)
lockin mouse off                                      # leave the mouse to the terminal; on: clicks work the board
lockin report                                         # report a problem (below)
lockin --version                                      # which LockIN this is
lockin date-order dmy                                 # read 5/12 as 5 Dec; mdy reads it as May 12; auto = region
```

**Reminders** are on as soon as you install. `install.sh` sets up a systemd user timer that runs
`lockin notify` every minute and pops up a desktop notification (`notify-send`) when a task is due,
whether the board is open or not. Each reminder pops up once, at its set time; one missed while the
laptop was asleep or off is skipped, not sent late.

- Don't want them? `./install.sh --no-timer`, or turn them off later in Settings or with `lockin remove-timer`.
- Turn them back on in Settings or with `lockin install-timer`. While they're off, the board's footer says so.
- No systemd (WSL, containers, some distros)? Install still works; it prints a cron line to use instead.

**Waybar** (other desktops; Omarchy's own bar uses the plugin above). Add to your waybar config:

```json
"custom/lockin": {
  "exec": "lockin waybar",
  "return-type": "json",
  "interval": 60,
  "on-click": "xdg-terminal-exec lockin"
}
```

Data: `~/.local/share/lockin/lockin.db` (set `LOCKIN_HOME` to use another folder). See [Your data](#your-data).

## Windows desktop

**Run from source**: install Python 3.10+ from python.org, then double-click `windows/run.bat`
(it uses the `pyw` launcher, or `pythonw` from PATH if there's no launcher).

**Build a single .exe**: double-click `windows/build.bat`. It produces `windows/dist/LockIN.exe`.

**Use**
- The top shows the day and date, how many tasks are to go today, your streak and a progress bar.
  Finished tasks fold away under **Done · N** (click it to show them). A task's ring colour is its
  priority; only High is also written out, and Overdue in red. Click **Long overdue · N** to see those tasks, or its button to move them all to today.
- Four tabs: **Today**, **Routines**, **Goals** (see [Goals](#goals)) and **Insights** (see [Insights](#insights)).
  On Goals, click a goal to open it. In there, the ring marks the step on Today done, a click on the rest edits a step,
  and right-click breaks one down, adds one after it, moves or deletes it. On Insights, hover over a
  square to see that day, click one to pick it, and use the buttons above for the filters (the last one lists your
  routines). A narrow window shows the latest weeks that fit; `‹` and `›` move through the year. Under
  **Needs a look**, a stuck task's ring marks it done, **Tomorrow** and **Keep it** do what they say, a click on the
  rest edits it, and right-click has them all plus **Drop**. Under **Routines**, **Pause** pauses one and a click on
  the rest edits it. Buttons at the top open **Upcoming** (calendar, with a count of
  tasks given a later date, by day) and **History** (clock: the last 30 days, with your completion rate
  and streak); press one again to go back. The same views as the terminal app.
- **+ New task** (bottom right, or `A`) opens the form inside the window: name, priority, day, time
  and reminder. Forms, Settings and confirmations all open inside the window, over the dimmed board.
- Click anywhere on the left of a task (the circle and around it) to finish it; click the rest of the
  task to edit it; right-click for quick actions. The little bar at the bottom says what happened, with
  **Undo**.
- Finished something yesterday and forgot to tick it? Right-click it, **Done on…** (or `Backspace`), and pick the day.
- In History, click a finished task to put it back on Today, or a missed or carried one to mark it done that day. In Routines, the switch pauses one.
- **Widget** (top right): a small, always-on-top, draggable panel with today's open tasks; click one to
  tick it off. The main window goes away while the widget is up; **open** on the widget brings it back.
- **Closing**: the window's X quits LockIN. If the widget is on screen, only the window closes and the
  widget stays; closing the widget then quits. (Settings can make the X switch to the widget instead,
  so reminders keep coming.)
- **Settings** (gear): theme (**System** follows Windows light/dark; **Black** is pure black for OLED
  screens), how typed dates are read, saving and loading a copy, close-to-widget and **Start with Windows** (opens LockIN as the
  widget when you log in; turn this on so reminders are never missed).
- Reminders show a Windows notification plus a card in the corner with **Mark done**.
- Only one LockIN runs: starting it again brings the open one to the front.

**Keys** (press `?` in the app for this list)

| Key | Does |
|---|---|
| `a` / `n` / `Ctrl+N` | new task (a routine on Routines) |
| `Space` / `x` | done / not done; pause / resume a routine; in History, reopen or mark done that day |
| `Backspace` | done on an earlier day |
| `Enter` / `e` | edit |
| `d` / `Delete` | delete (a routine asks first) |
| `p` | cycle priority |
| `m` | move an overdue task to today (on the **Long overdue** line: all of them; `Space` opens the line) |
| `s` | switch sort: priority ↔ time (Today and Routines, each on its own) |
| `Ctrl+Z`, `Ctrl+Y` / `Ctrl+Shift+Z` | undo / redo (last 5 changes) |
| `u` / `h` | Upcoming / History (again or `Esc` goes back) |
| `r` | Routines (again goes back to Today) |
| `Tab` / `Shift+Tab`, `1` to `4`, `i` | switch tab (`i`: Insights) |
| on Goals: `Enter`, `Esc` | open a goal, back to the list |
| on Goals: `Space`, `a`, `b`, `Shift+↑↓` or `K`/`J`, `←→`, `e`, `d` | the step on Today is done, add a step after this one, break it down, move it, fold, edit, delete |
| on Insights, the days: `↑↓`, `←→`, `PgUp`/`PgDn`, `Home`/`End` | a day, a week, four weeks, the first day or today; `↑↓` go round through Needs a look |
| on Insights: `f` / `Shift+F` | next / previous filter |
| on Insights, Needs a look: `↑↓`, then `Space`, `t`, `Enter`, `d`, `w` | a stuck task: done, tomorrow, edit, drop, keep it a week; `Esc` goes back to the days |
| on Insights, Routines: `↑↓`, then `Space`, `Enter`, `d` | a routine: pause, edit, delete (asks first) |
| `?` / `F1` | the shortcuts list (again closes it) |
| `↑↓` / `jk`, `Home`/`End`, `g`/`G` | move (`↑↓` wrap around at the ends) |
| `w` | switch to the widget |
| `Ctrl+,` | settings |
| `q` / `Ctrl+W`, `Ctrl+Q` | close the window, quit |

In a form: `Tab` moves between fields, `←→` change a choice, `Space` flips a switch or a day, `Enter`
saves, `Esc` cancels. Text boxes take `Ctrl+Z`/`Ctrl+Y` (undo/redo, a word at a time), `Ctrl+A` and
`Ctrl+Backspace` like any Windows text box. Dates and times are typed the same way as in the terminal app.

Data: `%APPDATA%\LockIN\lockin.db`. See [Your data](#your-data).

## Your data

Everything is in `lockin.db`. Beside it:

- `lockin.backup.db`: a copy made before each day's first change, replacing the last one. If `lockin.db` is ever
  damaged or missing, LockIN says so and asks before restoring it. The damaged file is kept.
- `lockin-2026.db`: a copy of the record as that year ended.
- `lockin.before-load-….db`: what was here before you loaded a copy. Load it to go back; delete it when you don't need it.

**Backups, and moving to another computer:** in Settings, **Save a copy** writes everything to one file. Take it to the other
computer (Linux or Windows, either way) and **Load a copy** there. It shows what's in the file and what it will replace, and
asks first. LockIN can stay open on both. (`lockin save` and `lockin load` do the same in the shell.)

- Loading replaces what's there; it doesn't merge. Ticks made on both computers can't be put together.
- The file isn't encrypted: anyone who has it can read your tasks.
- Your settings come along. Reminders don't: they're switched on per computer.
- A copy from a newer LockIN is refused, not changed: update LockIN there too.
- Don't keep `lockin.db` itself in a synced folder that two computers use at once.

`crash.txt`, if it's there, holds what went wrong the last time LockIN crashed (see below).

## Reporting a problem

In Settings, **Report a problem** opens a [GitHub issue](https://github.com/nikeshbharani/lockin/issues) in your
browser, with your system details filled in: LockIN's version, your system, terminal and the settings that change how it
looks. Never your tasks. Describe what happened, read it over and send it. Nothing is sent until you do.

**If LockIN crashes**, it saves the details and asks whether to report it. Say no, and the next **Report a problem**
includes that crash. Without a browser (over SSH, say), `lockin report` prints the details and the link.

Settings shows which LockIN you have at the bottom, as does `lockin --version`. A copy installed from a git checkout
also says its commit, and whether it had changes not committed yet.

---

## Tests

```bash
python3 -m unittest      # from the repo's folder; add -v to list them
```

`test_lockin_storage` covers `lockin.db` itself: damage and restoring, backups, failed saves
and several processes at once. `test_lockin_core` covers parsing, every repeat rule, once-per-day spawning, delete-stays-deleted, carry-over,
sorting, reminders and undo. `test_lockin_history` covers the record: events for every kind of change,
closing a day (done, missed, carried, paused), estimated days, the yearly backup and export.
`test_lockin_done_on` covers finishing a task on an earlier day, and undoing it. `test_lockin_goals` covers goals: which step
is on Today, repeats, levels, pace, deadlines and older databases. `test_lockin_today` covers the long overdue
tasks on Today. `test_lockin_insights` covers
Insights: the shades, filters, streaks, rates, weekdays, the usual day and timing. `test_lockin_copy` covers saving and loading a copy. `test_lockin_terminal` covers the `lockin` commands: reminders, Waybar and what they refuse.

### End-to-end tests (terminal app)

These open the real board and type into it, as you would. They need tmux, take about four minutes, and use a
throwaway home folder, so your own tasks are never touched:

```bash
python3 -m unittest discover -s tests -t . -p "e2e_*.py"     # all of them
python3 -m unittest tests.e2e_days                           # one file
```

`e2e_board` covers adding, ticking, undo, "Done back then" and History. `e2e_forms` covers selecting text, long
titles, Chinese and Japanese text and tiny windows. `e2e_days` covers midnight and days going by with the board open
(LockIN is told a different date; see `tests/run_lockin.py`). `e2e_terminals` covers odd terminal types,
`e2e_today` long overdue tasks, `e2e_goals` the Goals tab, `e2e_insights` the Insights tab, `e2e_mouse` clicks and the wheel, `e2e_settings` Settings, saving and loading, `e2e_scrolling` scrolling against key presses, `e2e_install` the installer and `e2e_random` random keys
(`LOCKIN_E2E_SEED` replays a run).

`e2e_windows_today`, `e2e_windows_goals` and `e2e_windows_settings` drive the real Windows app, its window never shown;
`e2e_windows_goals` has both apps open on the same data. They also run on Linux, with a Python that has Tk and a display (they're skipped otherwise). How it looks still needs a real
Windows PC.
