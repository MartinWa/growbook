# Calendar

The calendar shows one month at a time: planting events and the observations you chose
to show, so planned work and what actually happened sit on the same page. Selecting an
item opens a small panel; the records themselves are edited where they belong. Shared
behavior — saving, retries, navigation between pages — is in
[Getting started](getting-started.md).

## What appears

- **Planting events** appear automatically. An event with only a planned date sits on that
  date as planned; once it has an actual date it moves there and counts as done. An event
  whose actual date is in another month is not repeated in this one.
- **Diary observations** appear only when **Show in calendar** was ticked while writing or
  editing them. The tick is optional: an observation does not need to appear just because
  it has a date.
- **Planned tasks** are the calendar's own small notes for work ahead. A task with no
  completion date sits on its planned date. **Mark done** completes it, moves it to the day
  it was done and writes the records its links name — or starts the new planting it was set
  to start — as [To do](#to-do) describes; **Reopen task** clears the completion day and puts
  the task back on its planned date. A task may link any number of plantings, each carrying
  the event type a tick records on it, or be set to start a new planting instead, and the
  links are what the area, crop, variety and planting filters match. A task with no plantings
  is a general task; one saved before the planting picker existed may still carry links to an
  area, crop, variety or planting event until it is edited.
- **One item for the first recorded event.** When an observation records planting events,
  the calendar pairs it with the first of them and shows a single item that opens both, with
  the two icons side by side on one row and the observation's title as its text. The item
  sits on that event's date, so it follows the event when the two dates differ; the
  observation is placed on its own date only when the event falls outside the shown month.
  Any further events the same observation recorded appear as the events they are, each on
  its own date, and no other observation is ever paired with them. Clearing **Show in
  calendar** later keeps the events and removes only the observation's own label.
- **One item for one planting on one day.** An observation that recorded no event but is
  tagged with a planting is shown together with a single event of that planting on the
  observation's own date, even when the observation was written before the calendar
  existed. Only one clear match is paired: when the planting has several events that day,
  or the observation links several plantings, the records stay separate rather than
  guessing which event was meant. An event already paired with one observation is never
  paired with a second.
- **Photo-only observations without a title** are labelled with their localized date, so
  they still have a name in the month.
- **Each item is one row in its day**: an icon for its kind, then one line of text that
  wraps on a narrow screen. A planting event reads as its crop, then the variety, then the
  planting label, with whatever the label only restates trimmed off its front; an
  observation and a task read as their title or first note line. A paired observation and
  event show both icons. The grid does not spell out the state: a screen reader reads it
  from the label's accessible name, and the panel writes it out.
- **Today** is marked, and month and weekday names follow the interface language.

## Finding your way

- **Calendar** in the main menu opens the current month. **Previous**, **Next** and
  **Current month** move between months; the current month is taken from the garden's
  timezone, not the browser's.
- Weeks start on Monday. On wide screens the month is a table with one column per weekday;
  on narrow screens it becomes a list of the days that have something on them.
- **2000** is the earliest year, and **next year** the latest. A month outside that range
  is not found rather than an empty page, so old links fail visibly.

## Opening an item

Selecting a label opens a panel with its full title, its date, what kind of item it is, its
note and links to the records it belongs to. A task's meta names each of its linked
plantings with the event type a tick records on it. A combined item links both the observation
and the planting event; an event links to its planting. A task shows its planned date when
it was completed on another day, and carries **Mark done** or **Reopen task**, **Edit task**
and **Delete task**. **Escape** or the close button closes the panel and returns focus to
the label you opened. Clicking an item label still opens this panel; the separate day-cell
shortcut for [writing a task](#writing-a-task) does not change that.

A day shows up to three labels. **+N more** opens the same panel listing everything on
that day, and each label there opens its own panel. The open item and the open day are
both in the address, so a link to one can be shared. Opening a specific item wins over an
opened day, and changing the month or a filter closes both.

Without JavaScript the panel is part of the page, the close control is an ordinary link,
and every item still reaches its record.

## Filters

**Filters** narrows the month by item type, growing area, crop, variety and planting. The
filters combine, and they mean the same as in the diary: a planting match also includes
its crop, variety and area, and an area filter includes its subareas. The chosen filters
appear as chips that remove them one at a time, with **Clear filters** to start over.

Changing a filter stays in the same month, and **Previous**, **Next** and **Current
month** keep the filters, so a filtered month can be walked through. Back returns to the
previous view with its filters and controls intact. A filter or address the calendar
cannot read is not found rather than silently ignored.

## Writing a task

**New task** in the control row, beside the month navigation and the filters, opens a
form with a date, an optional title, an optional note, a **Repeats** section, a planting
picker, an event-type selector and a **When ticked** choice. The planting list is
collapsed behind an **Add plantings** button:
the button opens a panel holding the list, a search field that filters the rows as you
type, a **Choose all** button that ticks every row the filter currently shows — rows
hidden by the filter stay untouched, and with no filter that is every row — and a **Done**
button that closes the panel again; **Escape** closes the panel and returns focus to the
button. The list shows the plantings on planned or ongoing
cycles, each row naming crop, variety, growing area, year and label; several plantings
can be selected together, and the chosen ones are listed as chips outside the panel,
visible and removable while the list is collapsed. Without JavaScript the button stays
hidden and the plain checkbox list is shown. The event type is required when plantings
are linked, and a chosen event type needs at least one linked planting: ticking the task
records an event of that type on each linked planting, dated the day the task is done.
One of the title or the note is required. **Edit task** in the panel changes the same
fields, and **Delete task** asks for confirmation. A completed task keeps its completion
day when it is edited. Saving an edit drops any links to growing areas, crops, varieties
and planting events an older task may carry, because the form no longer offers them;
planting links are kept, including one whose cycle has since finished. The edit form says
so in a warning when an older task still carries such links.

**Repeats** makes the task recurring: **Never** (the default), **Every N days**, **Every N
weeks** or **Every N months**, with **Repeat interval** as the N. The repeat ends in one of
two ways, never both: **Repeat end date** is the last day an occurrence may fall on, and
**Repeat end count** is how many occurrences there are, the first one included. A monthly
repeat keeps the start date's day of the month, using the last day of a shorter month when
that day does not exist — one started on 31 January occurs on 28 February (29 in a leap
year) and back on 31 March. A repeat is set when the task is created; an existing one-off
task cannot be given one, and the way to stop a repeat is to delete it. Each occurrence is
an ordinary task with its own date, tick and panel, written when the repeat is saved and
whenever a calendar month is opened, so occurrences appear as you page to their month, and
the task's panel names the repeat it belongs to.

**Edit task** on an occurrence edits the whole repeat, not just that occurrence: the form
opens with the repeat's own values, and saving rewrites the occurrences that are still
ahead and unfinished, while past and already finished occurrences keep the text they had.
Changing the rule itself re-places those future occurrences on their new dates. **Delete
task** on an occurrence deletes the repeat and its future unfinished tasks and keeps the
past and finished ones as ordinary tasks.

**When ticked** chooses what ticking the task does: **Record events on the linked
plantings** (the behavior described above) or **Start a new planting**. The two never
combine — a task that starts a planting links no plantings. Starting one requires a
**Crop** and takes an optional **Variety**, **Growing area** and **Planting label**; a blank
label becomes the crop name, or crop and variety when a variety is chosen. What a planting
and its cycle are is described in [Plantings](plantings.md); the calendar only starts it,
as [To do](#to-do) describes. The choice is offered on one-off tasks and repeats alike, and
every occurrence of a repeat carries it.

With JavaScript, clicking an empty area of an in-month day cell opens the same form with
that cell's date preselected. Item links, buttons and inputs keep their own behavior, and
selecting text does not trigger the shortcut. **New task** remains the keyboard and no-JavaScript
path.

Every save carries a save key and a version, so an interrupted save can be retried without
creating a second task, and a form opened in one tab cannot overwrite a change saved in
another. A retried save that is no longer current changes nothing and explains why.
Saving a new task returns to the plain month the form was opened from, with no item
opened; saving an edit keeps opening the edited task's panel.

Task forms recover unsaved writing after reloads and language changes as described in
[Unsaved writing](getting-started.md#unsaved-writing).

## To do

Last in the side column, **To do** lists the month's planned tasks, collapsed until you
open it. Each row carries a tick, the day the task is planned for and the task itself,
which opens the same panel as the grid, and a task with several links names each of them
under the title. A tick completes the task and records what its links name: for each
linked planting it records an event of the task's chosen type, dated the day the task was
done, and a linked planting event of an older task is dated as done, in place, without
recording a second event. Dating an event that records a growing area also
makes that the planting's current area, and the tick's own line says so; see
[Events](plantings.md#events). A link that only describes where the work belongs is left
unchanged. An occurrence of a repeat is an ordinary row here and is ticked on its own day.

A tick keeps a date an event already has: two tasks may link one event, and the second
tick says the event is already recorded rather than moving it. Each linked planting gets
its own event from its own tick, so two tasks that link the same planting and are ticked
on the same day record two events; a retried or resumed tick never records a second one,
because every write carries a key derived from the submission. Reopening a task and
ticking it again is a new submission with its own key, so it records a second event on
the same planting.

A task set to **Start a new planting** ticks differently: having no linked plantings, it
instead creates a new planting in a new cycle, ongoing, with its start date set to the day
the task was ticked. The task records the planting it started — the panel shows it as
**Started planting** with a link to the planting — and reopening the task and ticking it
again reports that planting rather than starting a second one, so a re-tick never
duplicates it, unlike the second event a re-tick records on a linked planting. A start
that fails is reported like a link that cannot be written and is resumed the same way,
with **Finish this tick**. See [Plantings](plantings.md#status-start-and-completion) for
the cycle the tick starts.

A tick is final. It reports one line per link, and a link that cannot be written says why
and names the links the same tick already wrote. When a link fails — because that record
changed while the tick ran, or because it cannot be written — the calendar opens the task
with **Finish this tick**, which resends the same submission and writes what the first
attempt did not reach. Links a tick leaves alone on purpose, such as an event that already
carries a date, are reported and need no second attempt. The day the task was ticked with is
kept, so a retry afterwards — even the next day — writes the same day to the remaining links.
That offer belongs to the task that stopped: opening another task shows its own actions, and
the calendar's links do not carry the unfinished tick with them. **Reopen task** clears the
completion day only: the recorded event keeps its date, so reopening is
not an undo.
Ticking completes the task whatever a link reports, so a task is never left half planned.

## This time last year

The side column's first panel lists the same month one year earlier: planting events,
observations, tasks and any paired items, each linking to its record. It follows the
active filters, and a task appears on the day it was completed. **Add to this year** opens
the same task form with the previous year's title, note, plantings and day; the date is
always yours to choose, and saving creates an ordinary task in the shown month. The old
link shapes are mapped onto the picker: a planting link keeps its planting and event type,
and an outstanding event link becomes its planting with the event's type, while a task's
links to areas, crops, varieties and events it already recorded are left out, since the
form has no counterpart for them. An event item copies its planting and type whether or
not the event is recorded. Only plantings on a planned or ongoing cycle are preselected:
one whose cycle has since finished is left out, because the save would refuse it. Nothing
is copied into the current year automatically.

An observation copies its planting links, again only those on a planned or ongoing cycle.
Area, crop and variety tags have no counterpart
in the picker, so a copy of an observation tagged only with those starts unlinked and you
choose the record yourself.

## Monthly overview

Below **This time last year** is **Monthly overview**, collapsed until you open it: the
shown month's planting events, tasks and the observations you chose to show, in date
order, each on its own day and each opening the same panel as the grid. It lists the same
labels the grid does: an observation and the event it recorded share one row, and a task
you tick appears on the day you did it. It is a quick read of the month rather than a
complete archive. It lists observations only when they are marked **Show in calendar**,
exactly as the grid does, and it says so above its list. It also ignores the active
filters, so the whole month stays readable while the grid narrows, and an item opened from
it keeps the filters you chose: it opens the label the overview listed, stays expanded, and
returns focus to its row when you close the panel.

A month with nothing recorded or planned states that instead of showing an empty list.

## Month pictures

Each month has its own decorative picture in a column beside the title, the month name and
the stacked controls, and no month is cropped to fit the band it shares with them. Every
month ships the same 1200x600 frame, so paging never changes the height of the header.
Eight of the twelve illustrations are drawn at 3:2 and appear whole: each keeps every
pixel and sits centred in the frame with a transparent margin on the long axis. The other
four are drawn at 2:1 and fill the frame edge to edge. The browser loads the smallest of
those files that is still sharp on the screen. The picture stays beside the controls until
the phone layout, which hides it rather than folding it into the layout, and it carries no
text for assistive technology. The pictures are original artwork made for GrowBook.

## Read-only records

Planting events and diary observations are written where they belong: in
[Plantings](plantings.md) and [Diary](diary.md). Ticking a task is the one write the
calendar makes outside its own tasks: it records the chosen event type on each linked
planting, dated the day the task was done, dates a linked planting event of an older
task, or — for a task set to **Start a new planting** — creates a new planting, as
[To do](#to-do) describes. Every other change is made where the record lives, and the panel
links each item to it.
